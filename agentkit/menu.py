"""`ak`: the menu.  Numbers and single letters, and nothing else: on a terminal each one acts
the moment it is pressed, and from a pipe it is a line.

    agentkit                                                              14:02
    ────────────────────────────────────────────────────────────────────────
      Acme I  ━━━────────────   21% left  Zeta    ━━━━━━━━━━╸────   69% left

           atoll-speed-check  build   opus
           fable              review  astra

    atoll
    ›  1   atoll-speed-check  ║ pause  models  □ first  stop  3 of 5  ━━━╸──
       2   fix-api            fable  ● working                2 of 9  ━╸────
       3   web-portal         fable  ✓ done

      ↑↓←→ move   ⏎ open   n new   c config   esc leave

`n` asks for a name, then shows the orchestrator and both roles with the last created session's
chosen already.
Enter leaves naming to the orchestrator once it knows the work. The name is the row, the
status bar and the title of every message it sends until a rename of its conversation or
`ak orch rename` changes it.

A session is **working**, **needs you**, **done**, **idle**, **out of usage** or **paused**, and
nothing else exists: it works until it is done or it is blocked on him, or it rests with nothing
running, asked or owed, or its usage is spent until it comes back, or he paused it.
`watch.session_state` decides which, once, from the facts -- an expired login, its own runs, a
turn in flight, a seat nobody is in any more, what it last said with `ak notify` -- and every
screen here reads that one answer: the row, the top line, `ak orch list`, `ak orch why`, the
seat's own status bar and its window title.  `ak orch why <seat>` says what decided it.

A row is one line or two, each cell in a column of its own (`seat_cells`): number, name,
orchestrator, state, its progress (`progress`, from `~/.agentkit/state/plan-<session>.md`, under
any name a rename led from, else from its unfinished jobs) while it is not at rest, its work
waiting to land too, whatever its word how many tasks it has in flight (`own_tasks`), `2 tasks`,
`¶ unsent` where the owner left text unsent, and the line of that progress.
What the owner left unsent appears below the list (`detail`), and who builds and reviews in two
fixed lines under the usage (`crew_lines`), never what a seat said nor a task's squares.  Never
two state words on a row, never `N running`, and never a time estimate.

`ak orch list` carries, after the word, a tally of the runs that seat launched, read from
their run.json records and nothing else: `<n> running`, then one finished figure -- `<n> needs
you` (this week's interrupted, failed or errored runs, and its PASSes nobody merged, that
nobody has acknowledged) whenever there are any, otherwise `<n> merged` over the last seven
days; a seat that has launched nothing says `no runs yet`.

The title is `agentkit` and the clock, and says nothing about the machine or the build;
drawing the menu calls git for nothing at all; behind its first frame a detached process asks
origin whether ~/agentkit is behind and updates it (update_first).  A usage row is one
account's *shared* weekly meter -- the one every model of it draws on: a provider that lists
`accounts` has one row per account in config order, numbered in roman numerals (`Acme I`,
`Acme II`), each from its own reading, and a provider without them keeps its
single row.  A bar and `NN% left`, then `resets <weekday> <HH:MM>` in local time, then
`Fable 41%` for a scoped cap that reads differently, then `5h 40% left` for the 5-hour
window (`5h spent until 14:00` once it reads 100% used), then `1 reset in hand` while the
subscription holds usage-limit resets for the owner to spend from its meter, then `? <reason>`
when the last probe errored though the meter it read still stands, and `as of HH:MM` beside it when
that reading is older than half an hour, with the weekday when it is not from today.
A probe the endpoint would not answer says nothing at all: its reading stands as it was,
and past half an hour its age says the rest.
The bar's filled cells are in the text's colour, amber while its login ends soon; the rows run
in the order config.toml names their providers.  `—` is drawn
only when there is no shared week to draw -- no reading at all, or nothing but one model's
private cap -- and the words after it say why.  Everything else `ak usage` knows -- week
elapsed, headroom, budget, outlook -- stays in `ak usage`.

The main screen is live.  It draws at once from the cached meters, then probes every provider
in the background and draws again when the answer lands, and again every ten seconds after
that, so the clock, the seat rows, the counts and the usage stay true while it is open.  A
reading younger than `usage.PROBE_EVERY` is fresh, so the probe asks an adapter at most once a
minute -- the cadence is the host's and not this screen's -- and never blocks a keypress or a
draw.
Those ten seconds hold whatever stdin is, a script's half-written line included, and a key typed
during a draw is read by the next wait.  At rest one thing moves: on a terminal of 256 colours or
more each working seat's `●` breathes, all in one phase, on `motion`'s clock (`moving`); and
news seen while the menu is up moves once on it -- a `!` pulses, a `✓` settles, a usage bar
glides -- then is still.  A seat's models page follows its record within a second; other
sub-screens are read once, like any other question, except a project's feature switches, which
draw again within a second of their `list` landing.

Five keys: the numbers, `n`, `p` (the sessions you stopped, offered while there is one),
`c` (new seats' models, every model's effort,
providers, notifications, version), and Esc, which leaves, as it goes back from every
screen and question under it; `q` is no key.  Nothing needs a manual: the pointer lights what
a click there acts on and says nothing more of it on the key line.  A question typed inside the
menu is typed on its keys (`terminal.field`), so Esc cancels it at once.  From a pipe an empty
line or the end of input leaves, or goes back.
On a terminal one seat row is highlighted as well: ↑/↓, k/j and the wheel move it, Enter or a
click opens a seat, and a click on the key line does what its key does (`loop`,
`terminal.Keyboard`).  The row the owner points at shows its options (`seat_options`), which
← and → go along and Space, Enter or a click presses, the seat left closed.  Its `stop` closes
a done seat at once, and any other is asked about under its row, `Keep` or `Stop`.  A stopped
seat leaves its project for the past screen, `p` (`show_past`), listed by the day it closed;
Enter reopens it where it stopped and `x` asks before it takes it off.  `c` holds
the orchestrator, executors and reviewers of new seats, and a row's `models` its seat's: the
orchestrator moves the seat at once, the roles flip with the same keys
and save at once; new seats' `a` gives theirs to each ticked seat (apply_defaults).
`ak run status` and `ak browser` stay as commands for
orchestrators; the menu no longer offers them. A gone session keeps its row, and its number
reopens it; one you stopped has no row under its project, only its row on the past screen; an
ended run is its orchestrator's business, so no row ever says `press r`.

The screen is budgeted by height as well as width: the usage stays on top and the keys at the
bottom, and a list of seats longer than the room between them is drawn a page at a time -- on a terminal the page the highlight is on, which ← and →
turn, past the options of a row the owner points at, from a pipe the one `j` and `k` turn to -- and a row keeps the number it has in the whole list on whichever page
it is drawn, so what a number opens never depends on the page that is up.

`Ctrl-b m` inside a seat comes back here, that seat's row lit (`orch.left_seat`), and a click on
its bar's `models` or `close`, or `stop it` there (`statusbar`), presses that here, the seat again
after `models`.

On the server the menu is this process.  On a client -- a machine where install.sh recorded the
server's ssh alias in ~/.agentkit/state/server -- `ak` runs the same menu over `ssh -t <alias>
ak --client`.  `ak attach` is the same menu under the name the phone
key uses.
"""

import copy
import datetime
import decimal
import errno
import hashlib
import heapq
import json
import math
import os
import re
import select
import shlex
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
from collections import Counter
from contextlib import closing, contextmanager, nullcontext, suppress
from pathlib import Path
from types import SimpleNamespace

from . import channels, command_help, config, gitcall, handback, history, ledger, matrix, motion, notifications_page, notify, orch, owner, plan, staffing, terminal, transitions, update, usage
from . import (apply_panel, behind, carried, check_activity, current_roles, drop_list, effort_row, kept_count, live_sync,
               logins, look, machines, money, open_runs, parsed)
from . import pty_relay, record, releases, role_choices, role_draft, seat_options, session_rosters, size_table, standby, takers, warm
from . import table as tables, week_meters
from .harness import load as harness_plugin

KEYS = "n new   c config   esc leave"
STOP_ASK = "Stop {} and everything it runs?"   # what stopping a seat that is not done asks first
_CANCELLED = object()    # what _adapter_verbs says of a login a bare Esc stopped
PAGE_KEYS = "j more   k previous"   # added to the key line when the list runs to more pages
BORN = " new"            # the name of the row `n` makes: none of a seat's, which holds no space
BORN_KEYS = "⏎ start   tab models   esc back"
UNFILED = "not assigned yet"   # the heading of the seats no project has yet, the new row's too
LEAST = 3                # rows a page keeps; the usage block folds before it holds fewer
OPENS = 2                # lines a page keeps for the text a row opens before the usage folds
# The whole vocabulary, worst first: a rollup of seats says the one that wants him, and an idle
# seat sorts last in its project.  `watch.session_state` is what decides which of the six a
# seat is.
STATE_ORDER = ("needs you", "out of usage", "working", "done", "idle", "paused")
TICK = terminal.TICK     # the longest the main screen waits for a key before drawing itself again
WALK_EVERY = 60          # seconds one walk of a quiet run answers for: silence is told in hours, so
                         # a minute never shows, however many files a run's sandbox leaves behind
_WALKED = {}             # a quiet run's directory: when it was walked, on time.monotonic, and what
                         # that found
STIR = 1.0               # ... and the longest it goes between looks for a seat's word or the meters
LOOK_EVERY = 0.25        # ... the wait between two looks after the first: a word a seat holds for
                         # half a second is drawn, and looking costs four looks a second, less on a
                         # quicker host as all the screen's work is.  A wait of a hundred times what
                         # the last look cost spent a hundredth of a thread on any host, a third of
                         # what a screen over sixty gone seats may spend on a quiet one
                         # (tests/test_key_an_open_screen_at_rest_costs_little.py)
FIRST_LOOK = 0.05        # ... and before the first: the first frame has the interpreter that long
HUB_WAIT = 0.05          # the longest a key waits on the warm server before it goes cold
# A menu starts over once a read it asked for is owed STUCK times the slowest a read lately took
# to land, from its ask or its round's start, OWED at the least (`Live.stuck`).  A read slower
# than any lately raises that wait as it lands; as reads quicken it halves every SLOW_HALF
# seconds: a host where reads take 20 s waits minutes, a quick one OWED.  The slowest crosses the
# restart (SLOWEST), so one stuck again waits as long.
STUCK = 10
OWED = 3 * TICK
SLOW_HALF = 300
SLOWEST = "AK_MENU_SLOWEST"
CLOCK = time.monotonic   # a read is owed in the time its thread takes: not `time`'s, which a
                         # test stills to draw frame by frame
# What the `—` says, from the error the last probe left; the first match wins.  No pattern here
# guesses at a login: `token`, `401` and `login` turn up in lines a logged-in seat produces too,
# and the one party that can say is the harness's `auth` verb, which the probe asks and records.
UNREAD = ((re.compile(r"already reset"), "window reset"),
          (re.compile(r"without a name"), "bad reading"),
          (re.compile(r"returned no meters"), "no reading yet"))
USAGE = ("usage: ak [--client] [--dry-run]   "
         "(the menu; `ak attach` is the same)")
RUN_RECORDS = "run-records.db"   # under STATE: one independently replaceable row per run.json
_RUN_RECORDS = None
_SEAT_RECORDS = None
# The code `found` and `groups` are made and read in: a read crosses a restart only to the same.
CODE = hashlib.sha256(b"".join(Path(__file__).with_name(name).read_bytes()
                               for name in ("menu.py", "orch.py"))).hexdigest()


def read(prompt, default=None):
    """One line, stripped; `default` at end of input, which is how a script goes back.

    `terminal.readline` is where the line actually comes off stdin -- for every screen here
    and for the questions `orch` asks under them -- so the main screen's bounded wait and the
    sub-screens read the same stdin one after another with nothing stranded between them.
    """
    answer = terminal.readline(prompt)
    if not sys.stdout.isatty():
        print()    # the prompt was answered from a pipe: keep the transcript on separate lines
    return default if answer is None else answer.strip()


def rows(cfg, kept=None):
    """The seats, their runs and their groups, as the main screen reads them (`Live.read`), its
    rows `kept` between its reads (`v5o_groups`)."""
    with look.one_look():              # one look a read: filing, looking, drawing
        # stat'ed before the pass reads what they hold: a write after is news to the next read
        files = None if kept is None else seat_file_stats()
        found = orch.listing()
        records = run_records(rest_may_lag=True)
        orch.file_projectless(found, [state for _, state in records])
        return found, records, v5o_groups(cfg, found, records, look=False, kept=kept,
                                          files=files)


def config_mark():
    """config.toml's inode and mtime, None while there is none: a save replaces the file, a hand
    edit rewrites it."""
    try:
        stat = (config.HOME / config.CONFIG_NAME).stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns


def configured(cfg, mark):
    """(`cfg`, config.toml's mark now), the config read again where the file changed since it
    was read at `mark` (config_mark), whoever wrote it, as the main screen (`Live.configure`)
    and `c` (config_matrix) both follow it.  One that does not load, a hand edit with an error,
    leaves `cfg` until the file's next change."""
    now = config_mark()
    if now != mark:
        try:
            cfg = config.load()
        except (config.Error, OSError, ValueError, TypeError, KeyError):
            pass
    return cfg, now


# The config `c` or Subscriptions holds and config.toml's mark as it last read or saved it
# (holding): that config is written only over that file, and no other while it is held
# (_saved); None while no screen holds one, each putting back what it found as it closes
_held = None, None
# The harnesses `c` last drew, in their order (config.model_harnesses), for what is drawn or added
# over it on that visit; {} while no `c` is open
_stood = {}
# The mark of a config whose read is the caller's, maybe long gone: unlike any file's, a missing
# one's None too, so the first pass reads config.toml again (configured)
NOT_READ = object()
# What a screen says of a key whose save it refused, config.toml changed since it read it
CHANGED = "config.toml changed since this screen read it: that key was not taken"


class _Presses:
    """What presses on one visit to `c` changed of new seats' roles, on any page it opened: a press
    changes the config held in place, another window's save comes in one read anew (holding).

    `a` starts on the roles last worked in (`worked`: those a model taken out was in, if any) and on
    each that stands changed (`changed`).  No other, though sessions differ in it: the owner, 14 Dec
    2026, would not have to check every setting first "so not to mess things up"."""

    def __init__(self):
        self.worked, self.cfg = ["orchestrator"], None
        self._began, self._had, self._names = {}, {}, ()    # `_began`: a role before its first press

    def read(self, cfg):
        """Take in what was pressed on the config last held, and go on from `cfg` as it stands."""
        if self.cfg is not None:
            now = current_roles.roles_shown(self.cfg)
            pressed = [role for role in now if self._had[role] != now[role]]
            if pressed or {*self._names}.difference(config_models(self.cfg)):
                self.worked = pressed
            self._began = {role: marks for role, marks in {**self._had, **self._began}.items()
                           if marks != now[role]}
        self.cfg, self._had, self._names = cfg, current_roles.roles_shown(cfg), config_models(cfg)

    def changed(self):
        return [role for role, marks in self._began.items() if marks != self._had[role]]


# The presses of the visit to new seats' `c` that is open, None while none is
_presses = None


class Changed(Exception):
    """A save refused over a config.toml changed since it was read (_saved).  It closes the page
    it was made on, whose state was made of the config held, and the screen back says
    CHANGED."""


def holding(cfg):
    """`cfg`, or config.toml read again where it changed since the read `_held` keeps
    (configured), a read that loaded held in its place; one that did not leaves every save
    refused (_saved) until the file loads."""
    global _held
    now, mark = configured(cfg, _held[1])
    if now is not cfg:
        _held = now, mark
    if _presses and _presses.cfg is not now:
        _presses.read(now)
    return now


def _stale(cfg):
    """Whether a save of `cfg` would land over another than the file the config held (_held) was
    read as or last saved: `cfg` not that config, or config.toml changed since."""
    held, mark = _held
    return held is not None and (held is not cfg or config_mark() != mark)


def _reread(cfg):
    """`cfg` read again as `holding` reads it, for a page `c` or Subscriptions opened on the
    config held to draw; one a caller handed in, held by none, as it is."""
    return holding(cfg) if _held[0] is cfg else cfg


def _hub_wait():
    """How long a key waits on the warm server: HUB_WAIT, or its own WAIT where shorter; None
    where that has no limit."""
    return None if warm.WAIT is None else min(warm.WAIT, HUB_WAIT)


class _HubWake:
    """The warm server's word of each new read (`warm.subscribe`) for the main screen's wait: `fd`,
    its non-blocking socket, or None where no server answered, select refused it, or it ended."""
    fd = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *_):
        self.close()

    def connect(self):
        """Subscribed, where not yet, within HUB_WAIT (`_hub_wait`): whether it is."""
        if self.fd is None and (sub := warm.subscribe(CODE, wait=_hub_wait())) is not None:
            self.fd = sub
            try:
                select.select([sub], [], [], 0)
            except (OSError, ValueError):    # past FD_SETSIZE, or gone: no wait could select on it
                self.close()
        return self.fd is not None

    def drain(self):
        """Every word sent taken: whether one came.  An end or error closes it, never spun on."""
        woke = False
        while self.fd is not None:
            try:
                got = self.fd.recv(4096)
            except BlockingIOError:
                break
            except OSError:
                got = b""
            if not got:
                self.close()
            woke = woke or bool(got)
        return woke

    def close(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            with suppress(OSError):
                fd.close()


def _recorded_extra(state):
    """(name, inode, mtime) of every seat's session, plan and notify file in `state`, in name
    order: what `Live.recorded` keeps while `state` is unchanged (`parsed`), as each is written
    by a replace, which changes `state`.  Not a seat record, touched in place too, which
    `recorded` stats itself; nor a hook's word: `watch.hook_look` writes the seat record right
    after it, and a read woken between would draw the old word.  Only a file gone is passed
    over: any other error is raised, for `parsed` never to keep it."""
    found = []
    for name in os.listdir(state):
        kind, seat = config.seat_file_owner(name) or (None, None)
        if kind in ("session", "plan", "notify") and (
                name == f"{kind}-{seat}.{config.SEAT_FILES[kind]}"):   # no temporary beside one
            try:
                info = os.stat(os.path.join(state, name))
            except live_sync.GONE:
                continue
            found.append((name, info.st_ino, info.st_mtime_ns))
    return tuple(sorted(found))


class Live:
    """The main screen's usage probe and its reads, off the thread that draws, and their way of
    asking for a draw.

    The menu never waits for an adapter: it draws from state/usage.json, and this starts
    `usage.collect(refresh=True)` in a thread that writes that same file, so the *next* draw
    is the one that shows fresh meters.  A finished probe writes a byte to a pipe the read is
    already selecting on, so that next draw happens the moment the answer lands rather than at
    the following tick.  Every open menu on the box shares one cadence with the tick and with
    `ak usage` -- `usage.PROBE_EVERY` -- so a second seat's screen costs no adapter request at
    all.  The same pipe is how a seat's
    word moving anywhere asks for a draw, and how a read landing does: see `watch`; and how
    a warning does (`say`).  `cfg` is config.toml as it last loaded, read again
    whenever the file changes, whoever wrote it (`configure`).
    """

    def __init__(self, cfg, every=None):
        self.cfg, self.configured = cfg, config_mark()
        self.configuring = threading.Lock()   # one reload at a time (`configure`)
        self.every = usage.PROBE_EVERY if every is None else every
        self.started = None          # when the probe now running was started, or None
        self.thread = None
        self.lock = threading.Lock()   # so the pipe is never given back under a probe's write
        self.reader, self.writer = os.pipe()
        os.set_blocking(self.reader, False)
        os.set_blocking(self.writer, False)
        self.watcher, self.done = None, threading.Event()
        self.watching = threading.Event()  # clear while the owner is away
        self.watching.set()
        self.leaves = 0                  # how often the owner has gone away (`away`)
        self.reading = threading.Lock()  # held while a read lands and its pass is decided (`away`)
        self.seen = None                 # the records the last read was read from, as they stood
        self.looker = None               # the thread of the last pass looking at every seat
        self.passing = threading.Lock()  # held while a pass is going
        self.met = set()                 # the listed seats this menu has started a look for
        self._met_closed = set()         # seats in `met` last met or seen closed
        self._focused = False            # whether the pass holding `passing` is a focused pass
        self._look_owed = False          # explicit `look=True` arrived during a focused pass
        self.asked, self.looking = threading.Event(), False   # a read asked for, and a look
        self.last = None                 # where each read leaves the seats and their groups
        self.fresh_at = 0.0              # on time.monotonic: no warm read begun by then is
                                         # drawn over `last` (`back`, `apply_hub`), nor its own
        self._drawn_cfg = cfg            # the config `last`'s own read was made on (`read`)
        self.hub = _HubWake()            # the warm server's word of its reads (`connect_hub`)
        self._tried_hub = False          # subscribed, or tried, since the menu was last back
        self._primed_hub = False         # `last` is the server's, its stamp unknown (`watch`)
        self.read_from = None            # the seats and runs it read them from, a pass's too
        self._hub_at = 0.0               # last warm listing, unaffected by a row edit (`put`)
        self.kept = {}                   # each seat's row as its reads last decided it
        self.stamped = {}                # snapshot of `kept`'s stamps under `reading`, for `_look`
        self._looked = {}                # each gone seat's (stamp, clock) as `_look` last announced it
        self.said = []                   # warnings no notice has shown yet (`loop`)
        try:                             # its reads' slowest lately, the last menu's (`hand_on`)
            self.slowest = float(os.environ.pop(SLOWEST, 0))
        except ValueError:
            self.slowest = 0.0
        self.landed, self.owed = CLOCK(), None   # when a read landed, since when one is owed

    def close(self):
        """Give the pipe back, and wait on no thread: Esc leaves at once.

        Whatever a thread is in the middle of -- a read, a look -- is safe to leave there: every
        state file is written whole, and it is a daemon.  The lock is the point: a descriptor closed
        while a thread is writing could already be somebody else's file, and a byte in the wrong
        file is worse than a draw nobody asked for.
        """
        self.done.set()
        self.asked.set()                 # the watcher out of its waits, to see it is done
        self.watching.set()
        self.hub.close()
        with self.lock:
            for fd in (self.reader, self.writer):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            self.reader = self.writer = None

    def probe(self, now=None):
        """Start a probe when one is due and none is running; say whether one started.

        A menu nobody is sitting at is never probed.  The read still comes round on its own
        clock there -- the ten seconds are the read's promise, not the keyboard's -- but a
        script, a pipe or the smoke suite is nobody to spend a billed adapter call on, and
        the cache it draws from is answer enough for output nobody is watching fill.
        """
        now = time.time() if now is None else now
        if not sys.stdin.isatty():
            return False
        if (self.thread is not None and self.thread.is_alive()) or (
                self.started is not None and now - self.started < self.every):
            return False
        self.started = now
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()
        return True

    def _work(self):
        try:
            usage.collect(self.cfg, refresh=True)
        except (config.Error, OSError, ValueError, TypeError, KeyError):
            pass    # an adapter that cannot answer leaves the cache as it was; the row says why
        self._wake()

    def look(self, found, records, only=None, carry=()):
        """Look at every seat again (or `only`, for seats that just opened), off the read, and
        wait for none of it.

        The looks are `v5o_groups`' own -- each seat captured, decided, and written to its record
        and its bar -- in a thread of their own, so a seat whose capture hangs holds up no read
        and no draw: the read is the records as they stand, and a look landing has them read
        again (`ask`) for its words to be drawn.  They reuse the listing's run records when
        available, otherwise `v5o_groups` reads them here off the draw.  One pass at a time; one
        still going is not doubled, and a menu that has left starts none: whether this one
        started is the answer.
        """
        if not self.done.is_set() and self.passing.acquire(blocking=False):
            self._focused = only is not None
            self.looker = threading.Thread(target=self._look,
                                           args=(found, records, self.stamped, only, carry),
                                           daemon=True)
            self.looker.start()
            return True
        return False

    def _look(self, found, records, stamped=None, only=None, carry=()):
        unvisited = set(carry) if only is None else set()
        try:
            with look.one_look():      # a pass of its own, off the read's thread (`rows`)
                held = _RUN_RECORDS
                if (records is not None and held is not None
                        and held.root[:3] == (config.RUNS, config.STATE, os.getpid())):
                    held.reader.lend()
                if only is None and not unvisited:
                    v5o_groups(self.cfg, found, records, looked=self._looked, stamped=stamped)
                else:
                    v5o_groups(self.cfg, found, records, looked=self._looked, stamped=stamped,
                               only=only, unvisited=unvisited)
        except (config.Error, OSError, ValueError, TypeError, KeyError):
            pass    # a seat that cannot be looked at keeps what its record says
        else:
            unvisited.clear()          # completed pass covered every carried opening
        finally:
            # Restore unvisited openings and release `passing` under `reading` so no concurrent
            # refresh can take over `passing` before they are restored (`away`).
            with self.reading:
                if unvisited:
                    self._met_closed |= unvisited & self.met
                self.passing.release()
                self.meet()
        self.ask()

    def say(self, message):
        self.said.append(message)
        self._wake()

    def heard(self):
        """The warnings no notice has shown yet, once."""
        return [self.said.pop(0) for _ in range(len(self.said))]

    def read(self, look=False, began=None):
        """The seats, their runs and their rows, read now into `last`, the words as recorded, in
        a round that `began` then, its records' stats before it (`watch`).

        The one place the main screen reads them, and never between a key and its frame: a draw
        is whatever the last read left, so a key that moves the highlight costs a draw and
        nothing more, and one back from another screen, a seat among them, shows the list at
        once, read again behind it (`back`).  None begins while the owner is away, and one the
        owner leaves during is let go, back by its end or not: nobody draws it, and it starts no
        look (`away`).  With `look`
        every seat is looked at as well, behind it (`look`); and without, when one is listed
        that no pass of this menu's has looked at yet: a seat started elsewhere while the menu
        is open is drawn on what there is (`seat_row_state`), a word its bar has never been
        told, and opening it keeps every later look away for as long as its owner stays in it.
        The pass is always over every seat, each under the number it is listed by (`meet`).
        """
        with self.reading:
            if not self.watching.is_set():
                return
            leaves = self.leaves
            previous = self.read_from[0] if self.read_from else ()
        # timed as the wait is (`stuck`), from the ask it answers or its round's start if that
        # came first: its records' stats and all
        began = min(stamp for stamp in (self.owed, began, CLOCK()) if stamp is not None)
        read_started, cfg = time.monotonic(), self.cfg
        found, records, groups = rows(cfg, self.kept)
        with self.reading:
            if self.leaves != leaves:
                return
            if (read_started >= self._hub_at or cfg is not self._drawn_cfg
                    or found == self.read_from[0]):
                self.read_from = found, records
                self.stamped = {name: entry[0] for name, entry in self.kept.items()}
            else:
                # Only a closure new to this read can reveal a missed opening between live
                # listings. The warm frame already handled seats listed closed at the start.
                closed = (_closed_seats(found) & self.met) - _closed_seats(previous)
                # Keep a queued opening's records unless we discover another opening.
                queued = self._met_closed - _closed_seats(self.read_from[0])
                if not queued or closed - self._met_closed:
                    self._warm_listing(self.read_from[0])
                self._met_closed |= closed
            self.meet(look)
            # begun before a warm read drawn since, it is not drawn over it but on a reloaded config
            if read_started >= self.fresh_at or cfg is not self._drawn_cfg:
                self.last[:], self._drawn_cfg, self._primed_hub = (found, groups), cfg, False
                self.fresh_at = max(self.fresh_at, read_started)
            now = CLOCK()
            self.slowest = max(now - began, self.slowest * 0.5 ** ((now - self.landed) / SLOW_HALF))
            self.landed, self.owed = now, None

    def put(self, name, said):
        """What the owner just had seat `name`'s row say, drawn at once: put on the rows in hand,
        which no read begun before it lands over."""
        with self.reading:
            self.fresh_at = time.monotonic()
            for info in self.last[1][1] if self.last[1] else ():
                if info["name"] == name:
                    info.update(said)

    def decide(self, name, *, entering=False):
        """Look at seat `name` alone, off the draw, and have the word that records read: a pass over
        every seat takes seconds on a busy host, and one going may be past this one already."""
        found, records = self.last[0], self.read_from and self.read_from[1]

        def run():
            from . import watch
            with suppress(StopIteration, config.Error, OSError, ValueError, TypeError, KeyError):
                number, seat = next((i, s) for i, s in enumerate(found, 1) if s["name"] == name)
                if not entering or not watch.seat_closed_by_owner(name):  # warm frame before a stop
                    seat_row_state(self.cfg, seat, number=number, records=records)
            self.ask()
        threading.Thread(target=run, daemon=True).start()

    def meet(self, look=False):
        """Start a pass over what the last read read with `look`, for a seat it listed that no
        pass has looked at, or a focused pass for formerly closed seats that are now live."""
        found, records = self.read_from
        listed = {seat["name"] for seat in found}
        closed = _closed_seats(found)
        self.met &= listed            # one that went and came back is new
        self._met_closed = (self._met_closed & listed) | (closed & self.met)
        full = look or self._look_owed or bool(listed - self.met)
        opened = frozenset(self._met_closed - closed)
        if not full and not opened:
            return
        if full:
            started = (self.look(found, records, carry=opened) if opened
                       else self.look(found, records))
        else:
            started = self.look(found, records, only=opened)
        if not started:
            # Only a focused pass should avoid consuming an explicit refresh; an ordinary full pass
            # keeps coalescing concurrent explicit refreshes as before.
            if look and self._focused:
                self._look_owed = True
            return
        if full:
            self.met = listed
            self._met_closed = closed
            self._look_owed = False
        else:
            self._met_closed -= opened

    def ask(self, look=False):
        """Have everything read again, and with `look` every seat looked at, off the draw."""
        self.looking = self.looking or look
        if self.owed is None:
            self.owed = CLOCK()
        self.asked.set()

    def stuck(self):
        """The tick's log line saying why this menu starts over, once a read it asked for is owed
        far longer than its reads take (STUCK); else "".  It says how long none has landed,
        whether the watcher is alive, and each thread's innermost line of agentkit's own, so
        what held the read is on record."""
        now = CLOCK()
        if self.owed is None or now - self.owed < max(OWED, STUCK * self.slowest):
            return ""
        names = {thread.ident: thread.name for thread in threading.enumerate()}
        package, places = os.path.dirname(__file__) + os.sep, []
        for ident, frame in sys._current_frames().items():
            while frame and not frame.f_code.co_filename.startswith(package):
                frame = frame.f_back
            places.append(f"{names.get(ident, ident)} at " + (
                f"{os.path.relpath(frame.f_code.co_filename, config.REPO)}:{frame.f_lineno}"
                if frame else "no line of agentkit's"))
        alive = self.watcher is not None and self.watcher.is_alive()
        return (f"menu started over: no read landed for {now - self.landed:.0f} s, its watcher "
                f"{'alive' if alive else 'gone'}; " + "; ".join(places))

    def hand_on(self):
        """What the menu this one starts again as takes of it: how slow its reads were."""
        return {SLOWEST: repr(self.slowest)}

    def watch(self, last):
        """Read into `last` once, now, for the first draw -- in one new code started again on the
        same code it is the old one's (`warm.handed`), else the warm server's (`warm.latest`),
        read again within STIR -- then again in a thread
        within STIR of any record changing, or when asked (`ask`): the seats and their groups,
        for each draw to draw.

        Whatever decides a seat -- its own hook, the tick, `ak orch`, another menu -- writes the
        word to that seat's record and to its bar in one go, and a run's step, round and ending
        touch `config.runs_moved_path` before they move its bar (`handback.redress_seat`), so a screen
        that reads again when a record changes, as recorded, never shows a row its bar
        contradicts for longer than this.  A run at rest is the exception: a read finds one that
        moved only at its next full read, up to `open_runs.CEILING` later (the owner, 2 Nov 2026),
        and so is what git says of a checkout, held as long (`orch.git_dirs`).
        The records are noted before every read, so one written while it reads is still news.
        Looking is a `stat` per file -- its inode as well as its mtime, since every write
        replaces the file -- and a read of each seat record (`recorded`); nothing here captures a
        pane.  A read on news starts a look only when a seat is listed that it has not met
        (`read`), once, and writes nothing else,
        so no menu's read keeps waking another, or itself; each one landing asks for one draw.
        """
        self.last, handed = last, warm.handed(CODE)
        primed = handed or warm.latest(CODE)
        if primed:
            # a read in hand, read again at the watcher's first look: a read beside the first
            # frame would hold it back, the two on one interpreter.  Made by now, when is not
            # known: no warm read begun before is drawn over it but the server's own (`connect_hub`)
            last[:], self.seen, self.looking = primed, None, True
            self.fresh_at, self._primed_hub = time.monotonic(), not handed
            switches_handed(primed[1])
        else:
            began, now = CLOCK(), self.recorded()
            self.read(look=True, began=began)
            self.seen = now
        if self.watcher is None:
            self.watcher = threading.Thread(target=self._watch, daemon=True)
            self.watcher.start()

    def away(self):
        """The owner is going into a seat, or to the screen that opens one: nothing draws a read
        until the menu is back, so the watcher makes none, nor a `stat`, until `back`, and a
        read going as the owner leaves is let go when it ends (`read`); the seat opens at once,
        waiting at most on a read landing.  A seat listed while a pass was going still gets its
        own once that one ends, on what was read with it (`_look`): opened, it gets no other
        look while its owner is in it."""
        with self.reading:
            self.leaves += 1
            self.watching.clear()
        self.hub.close()

    def entered(self, session):
        # After away no read can land. On the first warm frame no pass has the seat yet,
        # and the watcher won't read until the owner comes back.
        name = session["name"]
        if self.read_from is None and name not in self.met and not session.get("closed"):
            self.met.add(name)
            self.decide(name, entering=True)

    def _warm_listing(self, found):
        # A warm frame carries no runs. Leave the read to the pass, if one is due.
        self.read_from = found, None
        self.stamped = {}

    def _take_hub(self, fresh, read_at):
        """Accept a newer warm server frame under `reading` and schedule any look its seats owe."""
        self.last[:], self.fresh_at, self._primed_hub = fresh, read_at, False
        switches_handed(fresh[1])
        if self.read_from is None:
            if self.met:
                self.met &= {s["name"] for s in fresh[0]} - _closed_seats(fresh[0])
            return  # the watcher's first read supplies the first pass
        self._hub_at = read_at
        if self.read_from[0] != fresh[0]:
            self._warm_listing(fresh[0])
            self.meet()

    def back(self):
        """The owner is back: the menu draws at once what the last read left, or the warm server's
        read where that began after it, waited on for HUB_WAIT at most (`_hub_wait`); and the
        watcher reads again behind it, every seat looked at, each read landing drawn as it lands.
        Away, no read of this menu's lands (`read`), so none lands between the two."""
        if self.last is not None and (got := warm.latest_stamped(CODE, wait=_hub_wait())):
            fresh, read_at = got
            with self.reading:
                if read_at > self.fresh_at:     # never an older read over a newer one
                    self._take_hub(fresh, read_at)
        self.watching.set()
        self._tried_hub = False
        self.owed = None                 # none was owed while away: its wait starts here
        self.ask(look=True)

    def connect_hub(self):
        """Subscribed to the warm server's reads, tried once each time back, and the read it made
        before this one heard drawn at once: its words are of later.  Where none answers, one is
        started for the next time (`warm.start`)."""
        if self._tried_hub or self.done.is_set():
            return
        self._tried_hub = True
        if not self.hub.connect():
            warm.start()
        elif self.apply_hub(catch_up=True):
            self._wake()

    def wake_fds(self):
        """What the main screen's wait wakes on: the probe pipe, and the hub where subscribed."""
        return self.reader if self.hub.fd is None else (self.reader, self.hub.fd)

    def drain_hub(self):
        """Whether the warm server said it read again since the last wait (`_HubWake.drain`)."""
        return self.hub.drain()

    def apply_hub(self, catch_up=False):
        """The warm server's last read drawn, while the owner is here, where it began after the
        read drawn or, `catch_up`, that is the server's own, its stamp unknown: whether it was."""
        got = warm.latest_stamped(CODE, wait=_hub_wait())
        if got is None:
            return False
        fresh, read_at = got
        with self.reading:
            if not (self.watching.is_set() and self.last is not None
                    and (read_at > self.fresh_at or catch_up and self._primed_hub)):
                return False             # never an older read over a newer one
            self._take_hub(fresh, read_at)
        return True

    def recorded(self):
        """usage.json, the runs' and tmux's moved marks, watch.json, the background a menu kept
        (terminal.kept), every seat record, and every seat's session, plan and notify files
        (`_recorded_extra`): each one's name, inode and mtime, and what each seat record holds;
        and each project's feature switches as its `list` last answered, so their landing is news
        too; and, once one is due again (`switches_due`), when the one it follows was asked: only a
        read asks for it, so a quiet reader's (`warm`) would else never come, and a throttled one
        that missed a whole cycle still sees the next as news."""
        found = []
        for path in (config.STATE / "usage.json", config.runs_moved_path(),
                     live_sync.seats_moved_path(), config.STATE / "watch.json",
                     config.STATE / terminal.KEPT):
            try:
                info = path.stat()
            except OSError:
                continue
            found.append((path.name, info.st_ino, info.st_mtime_ns))
        # Each seat record's stat and bytes in one open: its stat can stand while its words move.
        for _, path in config.seat_files("seat"):
            got = config.read_regular_stat(path)
            if got is not None:
                info, data = got
                found.append((path.name, info.st_ino, info.st_mtime_ns, data))
        with suppress(OSError):         # one that cannot be read now is read at the next round
            found += parsed.read(config.STATE, _recorded_extra)
        with _SWITCHES_LOCK:
            found += [(key, entry["rows"], entry["error"],
                       entry["asked"] if switches_due(entry) else None)
                      for key, entry in _SWITCHES.items()]
        return found

    def configure(self):
        """config.toml read again if it changed (configured) -- `c` in this window or another
        saved it -- and everything read again on it (`ask`), so every read, probe, draw and
        key after it acts on the config as saved.  The watcher and the draw both call it, one
        at a time, so a slow load never lands over a newer one."""
        with self.configuring:
            cfg, self.configured = configured(self.cfg, self.configured)
            news, self.cfg = cfg is not self.cfg, cfg
        if news:
            self.ask()

    def _watch(self):
        wait = min(FIRST_LOOK, STIR)   # the first look leaves the first frame the interpreter
        while True:
            self.asked.wait(wait)
            wait = LOOK_EVERY
            self.watching.wait()
            if self.done.is_set():
                return
            if not self.watching.is_set():
                continue                 # away since the wait: what it would read, nobody draws
            try:
                self.poll()
            except Exception:
                # This thread is the only one reading the menu's rows, so a round that raises is
                # dropped, not let end it, and what it could not read stays drawn as last read; a
                # full STIR, asked or not, so one that always raises never spins.
                self.done.wait(STIR)

    def poll(self):
        """One round of the watcher: the records noted, and config.toml read again if it changed,
        which asks for a read (`configure`); then, if the records moved or a read is asked for,
        everything read again and one draw asked for.  Whether it asked."""
        began, now = CLOCK(), self.recorded()
        self.configure()
        if now == self.seen and not self.asked.is_set():
            return False
        self.asked.clear()
        look = self.looking
        if look:
            self.looking = False     # a look asked for since is this one: it starts after
        self.read(look, began=began)
        self.seen = now              # only once the read lands, so one that raises tries again
        self._wake()
        return True

    def _wake(self):
        """Ask for one draw: a byte on the pipe the read is selecting on."""
        with self.lock:
            try:
                if self.writer is not None:
                    os.write(self.writer, b".")
            except OSError:
                pass   # nobody is waiting any more: the menu has moved on or come down

    def drain(self):
        """Take back whatever a finished probe wrote, so one answer asks for one draw.

        True where something had: the wait ended on news, and not on the clock.
        """
        try:
            return bool(os.read(self.reader, 4096))
        except (BlockingIOError, InterruptedError, OSError, TypeError):
            return False


def wait_key(prompt, timeout=None, wake=None):
    """One line, or None when `timeout` seconds pass with nothing typed and nothing to redraw for.

    `select` on stdin -- what macOS and Linux both have -- is the wait, and `wake` is the read
    end of the pipe a finished probe writes to, so the screen comes round on its own clock and
    again the moment there are fresh meters.  A key pressed while the screen is being drawn
    stays in the terminal's own line buffer, or in `terminal`'s, and is read by the next call:
    nothing typed is ever lost.  The wait is bounded whatever stdin is -- a keyboard, a pipe a
    script is dribbling into, a file -- because a half-written line must not be able to stop
    the clock.  A terminal's line discipline already grants that, so waiting on one is a
    single `select`; anything else is waited on by `terminal.wait_line`, which can be
    interrupted mid-line.  Either way `read` takes the line, and it is the only thing that
    does.  Only a stdin with no descriptor to wait on at all (a StringIO, a closed one) falls
    back to the plain blocking read, and so does a caller asking for no timeout.

    While the menu has the keyboard (`terminal.Keyboard`) there are no lines: the wait is
    `terminal.read_key`'s, the answer one `terminal.Key`, and no prompt is drawn.
    """
    if terminal.taken():
        return terminal.read_key(timeout, wake)
    if timeout is None:
        return read(prompt, "")
    try:
        keyboard = sys.stdin.fileno()
        terminal_input = sys.stdin.isatty()
    except (OSError, ValueError):
        return read(prompt, "")    # nothing to select on; the prompt has not been printed yet
    sys.stdout.write(prompt)
    sys.stdout.flush()
    try:
        if terminal_input:
            ready, _, _ = select.select([keyboard, *terminal._wakes(wake)], [], [], timeout)
            waiting = keyboard in ready
        else:
            waiting = terminal.wait_line(timeout, wake)
    except (OSError, ValueError, InterruptedError):
        return read("", "")        # the prompt is already on screen
    if not waiting:
        print()                    # the prompt this leaves behind belongs to the draw, not him
        return None
    return read("", "")


def moving(clock, wake=None, timeout=TICK, going=None, rest=True):
    """`wait_key` on the main screen, its digit wait and a card asked, and on a screen whose
    content is fetched: `timeout` seconds at most -- None, no end but `going()`'s, which it is
    then given -- and each of `clock`'s frames drawn while something moves and no key is
    waiting.  A key but the pointer's writes the last frame of the highlight's motion before it
    at once (`motion.Clock.rest`), whatever reads next, but to what draws itself again or goes
    on reading it (`rest` False: a card, `asking`).

    Only a wait that ran to its frame draws one.  One that ended before it, on news, returns
    None, its cells forgotten, for the caller to draw the screen again; so does one a resize
    ended, at any time, and the clock forgets what it had seen as well: a resize moves every
    cell, and the draw after it shows the values as they are (`motion.Clock.forget`).  So does
    one on content being fetched once `going()` says it has landed, looked at every frame
    whether or not anything moves, for the screen to draw what came.
    """
    until = time.monotonic() + (left := math.inf if timeout is None
                                else max(0, min(timeout, terminal.whole_in())))
    terminal.asked_again()          # a draw asked for before the one just made is answered
    while True:
        due = clock.wait()
        if due is None and going is not None:
            due = motion.FRAME      # nothing moves, and what is waited on is looked at as often
        look = time.monotonic() + (due or 0)
        key = wait_key("> ", left if due is None else max(0, min(due, left)), wake)
        if key is None and terminal.asked_again():
            clock.clear()
            (clock.settle if terminal.unseen() else clock.forget)()
            return None
        if rest and isinstance(key, terminal.Key) and key.name != "point":
            terminal.over(clock.rest())
        if key is not None or due is None or time.monotonic() >= until:
            return key
        if going is not None and not going():
            return None
        # `wake`'s word with nothing moving ends the wait too, its reader's to take, never spun on
        if (clock.wait() or 0) > 0 or wake is not None and time.monotonic() < look:
            clock.clear()
            return None
        terminal.over(clock.frame())
        left = until - time.monotonic()


def asking(clock, around, going=lambda: None):
    """How a screen drawn on `clock` asks yes or no: `ask(question, meaning, answer)`, the answer
    on the card terminal.confirm draws by `around(card, keys)`, which comes up on that clock as
    a page's rows do, as touched news, `asked`, from the first frame that shows it (`framed`,
    and `draw` on the ak screen).  Its frames are drawn while the answer is waited for
    (`moving`), `going()`'s fetch looked at, and a key, not the pointer, ends them, answered as
    it is read on the card as it was drawn: one that keeps it draws it at rest, as a resize
    does, and no more of it is drawn after one that answers, nor fades where it stood
    (`motion.Clock.lift`).  With nothing to draw, a key, a resize or the fetch landing alone is
    waited for, as on a page that draws nothing more.  Its highlight comes up with it, and news
    that moves the card, a count landing, moves the highlight with it (`motion.Clock.hold`):
    only a key or the pointer moves it on the card."""
    def wait():
        fetching, moves = going(), clock.wait() is not None
        if fetching or moves:     # no TICK's redraw where nothing moves: it scrolls eight rows
            key = moving(clock, timeout=TICK if moves else None, going=fetching, rest=False)
        elif (key := wait_key("> ")) is None:
            clock.forget()            # a resize: drawn as it is (moving)
        if key is None:
            clock.hold()
        elif key.name != "point":
            clock.settle()
        return key

    def ask(question, meaning, answer):
        clock.swept = None
        clock.touch(("asked",))
        clock.hold()
        answered = terminal.confirm(question, meaning, answer, around, wait)
        clock.lift()        # the card is gone, and what it lit by its place alone with it
        return answered
    return ask


def framed(clock, title, lines, at, card, keys, places=None, said=""):
    """`title`'s screen of `lines` (terminal.frame) drawn on `clock`, the card terminal.confirm
    asks on among them from line `at`, before the first where its top gives way, its lines
    there coming up on the clock (`asking`): the screen row of the card's first line.
    `places` are the screen's own on the lines over the card (page_places), nothing the pointer
    lands on while it asks (terminal.choose): by them the clock knows what the highlight left
    where it was, and fades it there (`motion.Clock.light`).  `said` is on the rule."""
    terminal.frame(title, lines, keys, places=places, said=said, drawn=lambda: clock.drawn(
        [(line, ("asked",), True, motion.fading(lines[line]))
         for line in range(max(0, at), min(len(lines), at + len(card)))], lambda line: 3 + line))
    return 3 + at


def fade_out(clock, rows):
    """Fade screen `rows` (from 1), as they stand, into the background in `motion.LEAVES`, and
    return once they are: a page calls it between the answer and the act, so its list never
    holds a row that has gone.  It hides reading them as they stand (terminal.standing), what
    moves on them too, settling the clock, mixing text and highlight backgrounds into the
    screen's, the frame loop, ending at once on a resize meanwhile without reading a key, and
    doing nothing where nothing can move (`motion.movable`) or the terminal no longer shows the
    last draw (`terminal.as_drawn`): the next draw lands the change.  What was sent while it
    faded, keys and clicks alike, is let go however it ends (terminal.drop_keys): it was aimed
    at rows that are going, and the screen after it would read it at rows moved under it."""
    if not terminal.as_drawn() or not motion.movable():
        return
    terminal.asked_again()          # a resize the last draw answered is none meanwhile
    leaving = terminal.standing(rows)
    if not leaving:
        return
    try:
        clock.settle()
        clock.clear()
        began, size, shown, due = motion.moment(), (terminal.width(), terminal.height()), {}, 0
        while not terminal.resized(due):
            now, step = motion.moment(), time.monotonic()
            done, amount = now >= began + motion.LEAVES, motion.eased((now - began) / motion.LEAVES)
            out = ""
            for row, parts in leaving:
                text = "".join(f"\033[{row};{column}H{terminal.fade(part, amount, backs=True)}"
                               for column, part in ([] if done else parts))
                text = text or f"\033[{row};1H\033[K"
                if shown.get(row) != text:
                    shown[row] = text
                    out += text
            if terminal.resized(0) or (terminal.width(), terminal.height()) != size:
                return              # resized, by a signal or not: no frame at the old layout
            terminal.over(out)
            if done:
                clock.last = time.monotonic()
                return
            due = max(0, step + motion.FRAME - time.monotonic())
    finally:
        if terminal.taken():
            terminal.drop_keys()


def fade_placed(clock, placed, what):
    """Fade the screen rows the last draw placed `what` on (`fade_out`) while that draw, `clock`'s,
    is up at the terminal's size: whether it was."""
    if not clock.up or clock.size != (terminal.width(), terminal.height()):
        return False
    fade_out(clock, sorted(at for at, (row, *_) in placed.items() if row == what))
    return True


def blink(cells):
    """Show what a press changed where it landed, never writing it back: its caller draws the
    screen right after, which writes whole every row `terminal.over` wrote over.

    Each row of `cells`, (screen row, first, last) from 1 as page_body's places count them, is
    written once in one update: its line as last drawn, those cells on the accent, or off it where
    they stood on it (terminal.flashed).  Then nothing until `motion.FADE` has passed on the motion
    clock, a resize or anything the keyboard sent ending it at once; nothing where none moves."""
    if not cells or not motion.movable():
        return
    terminal.asked_again()          # a resize the last draw answered is none meanwhile
    size = (terminal.width(), terminal.height())
    lines = terminal.on_screen()
    for row, first, last in cells:
        lines[row - 1] = terminal.flashed(lines[row - 1], first, last)
    frame = "".join(f"\033[{row};1H{terminal.cleared(lines[row - 1])}"
                    for row in dict.fromkeys(row for row, _, _ in cells))
    if terminal.resized(0) or (terminal.width(), terminal.height()) != size:
        return                      # resized, by a signal or not: no frame at the old layout
    # its start read before it shows: a clock moved by one who saw it is moved past its start
    began = motion.moment()
    terminal.over(frame)
    while motion.moment() < began + motion.FADE and not terminal.sent(motion.FRAME):
        pass
    terminal.resized(0)


def held_cells(places, row, *columns):
    """`row`'s cells in `places` -- matrix_key's {line: (row, cells)}, a cell that is a row of
    its own that row's -- those of `columns`, or all of them where none is named, where the
    screen up holds them as a click there reads them (terminal.held), a line of none all of it
    as a click reads it (terminal.under): [(screen row, first, last)] for `blink`, none of a
    line off the page or wider than the terminal, clipped to its width."""
    lines, width = terminal.on_screen(), terminal.width()
    cells = {cell[:3] for what, cells in places.values()
             for cell in cells or [(1, terminal.layout_width(), None)]
             if (cell[3] if len(cell) > 3 else what) == row and (not columns or cell[2] in columns)
             and cell[0] <= width}
    return [(at, first, min(last, width))
            for at in range(1, min(terminal.height(), len(lines)) + 1)
            if terminal.cells(lines[at - 1]) <= width
            for first, last, column in sorted(cells, key=lambda cell: cell[:2])
            if terminal.held(at, first)[0] == (row, column)]


def listed_seats(ordered):
    """`ordered`'s seats as `(checkout, name)` in screen order, for `alone`: one moved under
    another project has not stood as it was."""
    return [(project["checkout"], info["name"])
            for project in ordered for info in project["seats"]]


def alone(fewer, more):
    """The one row of `more` that `fewer` lacks, the rest standing as they were in the same order
    in both, else None: a row gone alone fades out and one arriving alone comes up, for "the row
    fades only when nothing else in the list changes at that moment, otherwise it goes at once"
    (the owner, 28 Nov 2026), on every list: "A single change animates and a batch lands at once"
    (6 Dec 2026)."""
    if len(more) == len(fewer) + 1:
        return next((row for n, row in enumerate(more) if more[:n] + more[n + 1:] == fewer), None)
    return None


class Back(Exception):
    """Esc, the end of input or a click on `esc back`, read while a screen waited on what it
    fetches (`waited`); or Esc out of a list another list opened (`config_add`)."""


class Fetch(threading.Thread):
    """`work()`, asked off the drawing thread from `began`; `answer` once it has landed."""

    def __init__(self, work):
        super().__init__(daemon=True)
        self.work, self.began, self.got = work, motion.moment(), {}
        self.start()

    def run(self):
        try:
            self.got["answer"] = self.work()
        except BaseException as exc:    # raised again on the drawing thread, as if asked there
            self.got["error"] = exc

    def answer(self):
        """What `work` answered, waiting for it; what it raised is raised here."""
        self.join()
        if "error" in self.got:
            raise self.got["error"]
        return self.got["answer"]


LEFT = "reading what each subscription has left"     # what `usage.collect` is waited on for
RUNS_DID = "reading what your runs did"              # what run history reads are waited on for


@contextmanager
def _uninterruptible():
    """Hold off Ctrl+C, Ctrl+\\ and Ctrl+Z -- both as terminal control signals on the process
    group (`terminal.no_control`) and as signals to this process -- while a job runs, restoring
    them once it finishes."""
    saved = {}
    try:
        for name in ("SIGINT", "SIGQUIT", "SIGTSTP"):
            number = getattr(signal, name, None)
            if number is not None:
                saved[number] = signal.signal(number, lambda *_: None)
    except ValueError:
        pass
    try:
        with terminal.no_control():
            yield
    finally:
        for number, handler in saved.items():
            signal.signal(number, handler)


def spinner_lines(doing, began, above, keys):
    """What a screen waiting since `began` says it waits on, `doing`, under the `above` lines
    under its rule and over its key line's `keys` lines: a blank under any line, then the words
    beside the spinner (motion.spinning) its clock turns in that line's third cell.  None on a
    screen they would fill: one that scrolls leaves the clock on rows moved."""
    said = [*([""] if above else []), "  " + motion.spinning(began)(motion.moment()) + " "
            + terminal.styled(terminal.cut(doing, terminal.layout_width() - 4), "dim")
            ] if doing else []
    below = keys + 1 if keys or not above else 0     # none in a key line's place (terminal.frame)
    return said if 2 + above + len(said) + below < terminal.height() else []


def waited(work, title, body=list, keys="esc back", keyboard=None, doing="", back=True,
           after=None, handoff=False):
    """What `work()` answers, asked off the drawing thread while the screen it is asked on waits
    on it: `title` over the lines `body()` lays out at the terminal's width and `keys`, as
    terminal.frame draws it, then, where the screen has room, what it waits on in words,
    `doing`, a spinner turning beside it (motion.spinning).  `work` may also be a `Fetch`
    already running.

    A fetch that lands within `after` (one frame by default) is simply had, and so is one with no
    keyboard to read, as it always was.  Over one that takes longer, on the keyboard a screen has
    -- or `keyboard`, taken for the wait -- the screen is drawn, and again after a resize, and its
    rule glides once the fetch is past motion.WAIT (motion.fetching), on the clock's own frames.
    Esc, the end of input or a click on `esc back` raises Back, `work` left to finish on its own
    and its answer unused; any other key is let go, and the pointer draws it again.  With
    `handoff`, a drawn wait reads one report at a time (terminal.waiting_input), so a stream of
    them cannot hold it past the answer, a click under way aside, and one of those keys queued as
    it lands raises Back (terminal.queued_keys).
    With `back=False`, the wait cannot be left: no key line is drawn, Ctrl+C, Ctrl+\\, Esc, a
    click and every other key are let go (including any already queued when it ends), and at
    the end of input it draws no more and still waits for the answer.
    """
    def leaves(key):
        return key.name in ("esc", "eof") or (
            key.name == "click" and terminal.under(key, spots).cell == "esc")

    with _uninterruptible() if not back else nullcontext():
        fetch = work if isinstance(work, Fetch) else Fetch(work)
        fetch.join(motion.FRAME if after is None else after)
        given = (fetch.is_alive() and not terminal.taken() and keyboard is not None
                 and keyboard.take())
        keys, handoff = (keys, handoff) if back else ("", False)
        spots = None
        eof = False
        try:
            with (terminal.no_control() if not back and given else nullcontext(),
                  terminal.waiting_input() if handoff else nullcontext(()) as queued):
                while fetch.is_alive() and terminal.taken() and not eof:
                    lines = body()        # laid out again after a resize: no line wider than it
                    said = spinner_lines(doing, fetch.began, len(lines),
                                         len(terminal.key_line(keys)))
                    lines = [*lines, *said]
                    clock = motion.Clock()
                    spots = terminal.frame(title, lines, keys, waits=len(said),
                                           drawn=lambda: clock.drawn((), None, began=fetch.began))
                    if said:              # under the header and its rule
                        clock.start([(2 + len(lines), 3)], motion.spinning(fetch.began))
                    key = moving(clock, timeout=TICK, going=fetch.is_alive)
                    while key is not None and (not back or key.name != "point"):
                        if back and leaves(key):
                            raise Back
                        if key.name == "eof":
                            eof = True
                            break
                        # an ordinary wait reads on through the keys queued as the answer lands
                        if (handoff or not back) and not fetch.is_alive():
                            break
                        key = moving(clock, timeout=TICK, going=fetch.is_alive)
                if spots is not None and any(map(leaves, queued)):
                    raise Back
                return fetch.answer()
        finally:
            if not back and terminal.taken():
                terminal.drop_keys()
            if given:
                keyboard.give()


@terminal.clicks_its_own
def pause(*lines):
    """Say something and, when someone is there to read it, wait until they have: Esc or Enter,
    in a frame while the menu holds the screen, whose pages ↑/↓ turn, so none of a note taller
    than the screen is lost; else printed where the terminal was given back, with only the keys
    taken so Esc goes back at once here too.  Its lines are no row: no pointer takes a highlight
    off them, which Enter would then only bring back (`terminal.unseen`).  It comes up as a page
    does."""
    if terminal.taken():
        top, clock = 0, motion.Clock(page=True)
        while True:
            body = ["  " + part for line in lines for part in
                    (terminal.wrap(line, terminal.layout_width() - 2) or [""])]
            room = max(1, page_room([], "esc back"))
            top = max(0, min(top, len(body) - room))
            spots = terminal.frame("note", body[top:top + room],
                                   drawn=lambda: clock.drawn((), None))
            key = terminal.read_key() if clock.wait() is None else moving(clock)
            if key is None or key.name == "point":
                continue
            clock.settle()
            if (key.name in ("esc", "enter", "eof")
                    or key.name == "click" and terminal.under(key, spots).cell == "esc"):
                return
            top += room * terminal.step(key)
    for line in lines:
        print(line)
    if sys.stdin.isatty() and sys.stdout.isatty():
        with closing(terminal.Keyboard(screen=False)) as keys:
            if not terminal.taken():
                keys.take()
            read("esc back ", "")


def seat_state(cfg, session, **facts):
    """What this seat is, in the one vocabulary: `watch.session_state` and nothing else.

    Every reading of a seat on every screen comes through here, so no listing can invent a
    word or a reason of its own.  `facts` are one draw's shared records, numbers and index.
    """
    from . import watch
    return watch.session_state(session["name"], session=session, cfg=cfg, **facts)


def seat_row_state(cfg, session, look=True, **facts):
    """The same answer, off a fresh look at the seat, with its bar brought up to it.

    A drawn row is what a seat's screen has always been read from and what its bar has
    always been refreshed from, beside the watch tick: the two agree because they read the
    one function. Drawing writes no word of its own; the tick is what writes that down.
    Without `look` the row is the word as recorded -- what whoever looked last wrote to the
    record and the bar together -- and nothing is captured or written; a seat nobody has
    recorded yet is decided on what there is, until a look records it, and so is a gone one,
    which has no screen to look at and whose reason names the number it is listed by now.
    """
    from . import watch
    if look:
        return watch.announce_state(session, cfg=cfg, look=True, **facts)
    recorded = watch.seat_read(session["name"])
    if recorded.get("word") and not any(session.get(key) for key in orch.CLOSED):
        return {"word": recorded["word"], "reason": recorded.get("reason"),
                "unsent": recorded.get("unsent"), "since": recorded.get("word_since"),
                "resumes_at": (recorded.get("usage_wait") or {}).get("until")}
    return seat_state(cfg, session, **facts)


def status(session, cfg=None):
    """(what the row says about the seat, the time that became true or None)."""
    found = seat_row_state(cfg, session)
    return found["word"], found["since"]


def state(session):
    """The one word the row says about that seat."""
    return status(session)[0]


def selection_of(cfg, name):
    """The seat's saved selection -- its orchestrator, executors and reviewers -- or None
    where it has none, or one that no longer reads."""
    try:
        return config.load_session(cfg, name, required=False)
    except config.Error:
        return None


def row(cfg, number, session):
    """One seat's cells: number, name, worker, word, reason, age."""
    selection = selection_of(cfg, session["name"])
    found = seat_row_state(cfg, session)
    text = found["reason"]
    # the word is aged from when it began, and from the seat's own start where
    # nothing knows when that was, which is what the row has always shown
    since = found["since"]
    return [str(number), session["name"], selection["orchestrator"] if selection else "-",
            found["word"], text, orch.age(since if since is not None else session["created"])]


def tally(counts):
    """What a seat's runs add up to, for `ak orch list`: `1 running · 1 merged`,
    `0 running · 1 needs you`, or `no runs yet` for a seat that has launched nothing.

    `counts` is the seat's entry from handback.seat_tallies -- (running, needing him, merged) -- or
    None.  Endings that need him come before the merges, because they are what the number
    is for; the merges are the last seven days' only.
    """
    if counts is None:
        return "no runs yet"
    running, look, merged = counts
    return f"{running} running · " + (f"{look} needs you" if look else f"{merged} merged")


def rollup(words):
    """The one word a group of seats and runs reads: the one that wants him first."""
    return min(words, key=STATE_ORDER.index) if words else "done"


def projects(cfg, found):
    """Group rows without changing the global seat numbers used by Discord and selection.

    Kept for older tests; the menu itself draws `v5o_groups`, which is seats only.
    (`ak orch list` reads its tallies straight from `menu.run_records()`.)
    No run ever makes a project or a row here either: `runs` stays
    empty and every group comes from a seat.
    """
    from . import handback
    groups = {}

    def group(repo, fallback="no project"):
        name = orch.project_name(repo, fallback)
        return groups.setdefault(name, {"name": name, "rows": [], "runs": [], "words": []})

    # one pass over run.json for the rows' tallies
    records = run_records()
    tallies = handback.seat_tallies(state for _, state in records)
    for number, session in enumerate(found, 1):
        item = row(cfg, number, session)
        counts = tallies.get(session["name"])
        item.append(tally(counts))
        project = group(session.get("repo"))
        project["rows"].append(item)
        project["words"].append(item[3])
    for project in groups.values():
        project["rows"].sort(key=lambda item: item[1])
        project["word"] = rollup(project["words"])
    return [groups[name] for name in sorted(groups)]


# --- v5o: the menu at rest answers one question ---------------------------------
#
# The menu at rest is the header, the usage block and the keys line exactly as
# they are today, and between them one line that answers the question
# (`nothing needs you` / `N need you`), then the projects. A seat row is who,
# how many, worker, sentence, progress. Run rows only when they are somebody's
# problem. See docs/cli-design.md for the visual system; every helper it names
# lives in agentkit/terminal.py and is used here, never re-implemented.


def job_for_seat(seat_name):
    """(done, total, waiting_on) over the seat's unfinished jobs, or None without one. No fake bar.

    Reads each job's receipt through `job.read_jobs`, nothing without one. A job is the seat's
    until it records `finished_at`, when its `seat` -- that field alone, never the job's
    directory name -- leads here through rename pointers: an orchestrator renamed since
    launched it under its old name. `done` is
    tasks merged, passed or skipped of all those jobs' tasks; `waiting_on` is the first
    job's `waiting on <dep>` sentence. Unreadable or task-less jobs are no job at all.
    """
    from . import job as jobs   # here, not at the top: a job runs through run.py, the whole loop
    try:
        receipts = jobs.read_jobs()
    except OSError:
        return None
    done = total = 0
    waiting = ""
    for job in receipts:
        if job.get("finished_at"):
            continue
        try:
            owner = config.resolve_session(job["seat"]) if isinstance(job.get("seat"), str) else None
        except config.Error:
            owner = None
        if owner != seat_name:
            continue
        said = (job.get("waiting_on") or job.get("waiting") or
                job.get("waiting_for") or job.get("blocked_on"))
        if isinstance(said, dict):
            said = said.get("dep") or said.get("name")
        waiting = waiting or (str(said).strip() if said else "")
        tasks = job.get("tasks")
        if isinstance(tasks, dict):
            tasks = tasks.get("items", [])
        if not isinstance(tasks, list):
            try:
                counted = (int(job.get("done", job.get("merged"))),
                           int(job.get("total", job.get("tasks_total"))))
            except (TypeError, ValueError):
                continue
            done, total = done + counted[0], total + counted[1]
            continue
        total += len(tasks)
        for task in tasks:
            if not isinstance(task, dict):
                continue
            status = str(task.get("status") or task.get("state") or
                         task.get("result") or "").strip().lower()
            if status in ("merged", "pass", "passed", "skipped", "done",
                          "ok", "complete", "completed"):
                done += 1
    return (done, total, waiting) if total > 0 or waiting else None


def seat_progress(name):
    """(done, total) behind a working seat's bar: its plan, else its unfinished jobs.

    (0, 0) with neither. The menu row and the seat's own status bar both read this one
    helper, so the two always draw the same bar.
    """
    from . import watch as _watch
    try:
        done, total = _watch.plan_progress(name)
    except (OSError, ValueError):
        done, total = 0, 0
    if total > 0:
        return done, total
    job = job_for_seat(name)
    return (job[0], job[1]) if job else (0, 0)


# The three squares of a task in flight: build (its executor, its checks, a fix after review),
# review, land (the line, the merge, the deploy until it proves itself live).
STEPS = {"executor": (0, "building"), "fixer": (0, "fixing"), "done-when": (0, "checking changes"),
         "reviewer": (1, "reviewing"), "merge": (2, "merging")}


def task_stage(state):
    """The stage square (0 build, 1 review, 2 land) of an in-flight run.

    A real fixer stays at build (`step` executor/fixer, or an own PR waiting on its fixer);
    a `review_pr` with no step yet, a run parked before review, or one waiting on a reviewer
    belongs at review.
    """
    try:
        if not isinstance(state, dict):
            return 0
        if state.get("own_pr") and state.get("own_pr_wait"):
            return 0
        step = state.get("step")
        pending = state.get("review_pending")
        if isinstance(step, str) and step in STEPS:
            if step == "done-when" and state.get("state") != "running" and (
                    (isinstance(pending, dict) and pending.get("parked"))
                    or transitions.exhausted_wait(state) == "reviewer"):
                return 1
            return STEPS[step][0]
        if (transitions.exhausted_wait(state) == "reviewer"
                or (state.get("review_pr") and not record.review_off(state))
                or (isinstance(pending, dict) and pending)):
            return 1
        return 0
    except (ValueError, TypeError, AttributeError):
        return 0


def _worker_birth(state, now):
    # A recycled pid can match a previous loop's marks. A birth in the future
    # is no usable bound after a clock correction.
    identity = state.get("process_identity")
    born = identity.get("started_at") if isinstance(identity, dict) else None
    return born if record.finite_number(born) and 0 < born <= now else 0


_WAIT_REASONS = ("retry", "GitHub retry", "remote retry", "required checks", "GitHub mergeability")


def _wait_mark(state):
    wait, pid = state.get("transient_wait"), state.get("pid")
    if (isinstance(wait, dict) and isinstance(wait.get("reason"), str) and wait["reason"] in _WAIT_REASONS
            and type(pid) is int and pid > 0 and type(wait.get("pid")) is int and wait["pid"] == pid):
        return wait


def _retry_mark(state):
    wait = _wait_mark(state)
    return wait if wait and wait["reason"] == "retry" else None


def _retry_wait(wait):
    from . import turns
    reason, since = wait.get("reason"), wait.get("since")
    # These marks date one poll, not the wait for the answer.
    if reason == "required checks":
        return "waiting for checks", None
    if reason == "GitHub mergeability":
        return "waiting for GitHub", None
    if reason in ("remote retry", "GitHub retry"):
        return reason, since
    # GitHub allowance resets and harness swaps share the generic retry mark
    # with model backoff. A swap can write it again every SWAP_POLL.
    if reason == "retry" and record.finite_number(since) and wait["until"] <= since + turns.SWAP_POLL:
        since = None
    return "waiting to retry", since


_SLOT_CAUSES = {
    "waiting for memory": "memory",
    "waiting for ak's memory": "unit memory",
    "waiting for the unit's memory": "unit memory",
    "waiting for the runs' CPU": "cpu",
    "waiting for disk": "disk",
    "waiting for the host to calm": "load",
    "waiting for thread slots": "count",
    "waiting for steady readings": "steady",
}


def _slot_wait(state, now):
    """Short reason, start and status sentence from the same look at the queue."""
    from . import gate
    slot = "waiting for a slot"
    kind, reason = state.get("slot_wait_kind"), record.text(state, "slot_wait_reason") or ""
    saved_pause = kind == "paused" or reason.strip() == gate.slot_line(None)
    paused = "paused", None, gate.slot_line(None)
    setup = "waiting for setup"
    queued = state.get("queued_at")
    if state.get("state") != "queued" or state.get("slot_waiting") is not True:
        if kind == "setup":
            return setup, None, setup
        return paused if saved_pause else (slot, queued, slot)

    started = transitions.slot_started(state)
    since, last = state.get("slot_wait_since"), state.get("slot_wait_at")
    dated = any(key in state for key in gate.SLOT_WAIT_CLOCK)
    valid_start = gate._valid_refusal_interval(since, last, now) and started <= since
    valid = valid_start and last <= now and transitions.first_queued(state) <= (last if saved_pause else since)
    if kind == "setup":
        if reason.startswith("waiting for ") and reason.endswith("'s setup on this machine"):
            return setup, since if valid else None, reason
        return setup, None, setup

    try:
        (at, _, queue, _, _, turns, _), head_since, unconfirmed = gate._queue_snapshot(strict=True)
    except (record.StopRequested, gitcall.Stopped):
        raise
    except Exception:
        at, queue, turns = None, [], {}

    view = gate._slot_display(state, started, queue, turns)
    ahead, mark, paused_at = view.ahead, view.paused, view.edge

    if mark:
        # Only the gate's own paused poll resets queued_at to the time of the refusal,
        # and the seat's last pause edge bounds that refusal to the current pause.
        if (at and kind == "paused" and reason == gate.slot_line(None) and valid
                and ahead is None and record.finite_number(queued) and queued == last
                and transitions._first_time(state.get("started_at")) <= since
                and record.finite_number(paused_at) and 0 < paused_at <= since):
            return "paused", since, gate.slot_line(None)
        return paused
    position = gate.slot_line(ahead) if ahead is not None else slot
    unknown = slot, None, position
    if saved_pause:
        return paused if mark is None and ahead is None else unknown
    if at is None or (ahead != 0 and view.resumed):
        return unknown
    if ahead == 0:
        confirmed, since = gate._display_head(state, view, at, head_since, unconfirmed, now)
        if not confirmed:
            return unknown
    if ahead:
        if kind == "count" and re.fullmatch(r"waiting for a slot · [1-9][0-9]* ahead", reason):
            return slot, since if valid or (valid_start and view.saved) else None, position
        return unknown

    if dated:
        if ahead is None or not valid_start:
            return unknown
        # Only older receipts need the queue's dates to establish continuity.
        if "slot_wait_turn" not in state:
            if not valid or not 0 < head_since <= last:
                return unknown
            if since is not None and head_since > since:
                since = None
    elif transitions.launched_name(state) and not view.exempt:
        # A readable seat with no pause history cannot have interrupted this old refusal.
        if not reason or (ahead is None and not (paused_at == 0 and 0 <= at < transitions.first_queued(state))):
            return unknown

    # The oldest receipts kept only a sentence, even for an unlisted run.
    if not dated and kind is None and reason:
        kind = _SLOT_CAUSES.get(reason.partition(" · ")[0])
        state = dict(state, slot_wait_kind=kind)
    elif at and ahead is None and not 0 < at < transitions.first_queued(state):
        # Older gates could record a refusal without rewriting a queue that predates the waiter.
        return unknown

    cause = gate._wait_cause(state)
    if cause and cause[1] in _SLOT_CAUSES:
        if _SLOT_CAUSES[cause[1]] != cause[0]:
            return unknown
        # An undated resume can inherit the previous worker's retry mark and reason.
        if not dated and started and (state.get("resume_from") or not _retry_mark(state)):
            return slot, queued, position
        return cause[1], since, reason.strip()
    if dated or kind == "count":
        return unknown
    return slot, queued, position


def _worker_wait(state, now):
    """What holds this worker and since when, or None only for a moving worker."""
    from . import gate, host, watch   # here, not at the top: watch imports this module
    unknown = "waiting", None
    try:
        # Ask about the wait first: if the delivery owner dies between reads, the
        # loss of its wait must not look like a return to work.
        if gate.gate_turn_note(state):
            turn = state["gate_turn"]
            rank = turn.get("since")
            start = turn.get("wait_since", rank)
            if record.finite_number(start) and record.finite_number(rank) and start < rank:
                start = None
            return gate.GATE_WAIT, start
        until = watch.loop_wait(state)
        if until == math.inf and state.get("delivery_wait"):
            return "waiting to merge", None
        if until > now:
            return _retry_wait(state["transient_wait"])
        if handback.pending_handoff(state):
            return "waiting to start", state.get("launch_started_at")
        if state.get("slot_waiting"):
            return _slot_wait(state, now)[:2]
        if state.get("frozen_since"):
            return "frozen", state["frozen_since"]
        if "pid" not in state:
            return unknown if "process_identity" in state else None
        # Recovery spares a PID when /proc is unreadable. Showing work needs
        # a recorded birth we can still confirm.
        birth = handback._birth(state)
        if birth is None or not record.process_active(state):
            return unknown
        pid, boot, ticks = birth
        stat = host.proc_stat(pid)
        if stat is None or stat.exited or stat.start != ticks or host.boot_id() != boot:
            return unknown
        # A stopped worker retains its PID and its step. The kernel gives no stop time.
        if stat.state in ("T", "t"):
            return "worker suspended", None
        return ("frozen", None) if host.frozen_cgroup(pid) else None
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        return unknown


def _working_step(state, born, now=None):
    step, at = record.text(state, "step"), state.get("step_at")
    # spawn_bg can transfer a slot the launcher claimed before this worker was born.
    slot = transitions.slot_started(state)
    if record.finite_number(at) and 0 < at < born:
        return "preparing", slot
    if slot and not (record.finite_number(at) and at >= slot):
        # Admission keeps the previous loop's step. Only a retry by this same loop
        # picks it up again, after sleeping and then queuing for a new slot.
        wait, queued = _retry_mark(state), state.get("queued_at")
        if not (wait and all(map(record.finite_number, (at, wait.get("since"), wait.get("until"), queued)))
                and 0 < at <= wait["since"] < wait["until"] <= queued <= slot):
            return "preparing", slot
        at = slot
    else:
        now = time.time() if now is None else now
        wait = _wait_mark(state)
        if (wait and all(map(record.finite_number, (at, wait.get("since"), wait.get("until"), now)))
                and 0 < at <= wait["since"] < wait["until"] <= now):
            # A completed same-step sleep keeps step_at, so renewed work dates from its end.
            at = wait["until"]
    if step == "executor" and state.get("own_pr") and state.get("own_pr_wait"):
        return "fixing", at
    if step in STEPS:
        return STEPS[step][1], at
    return "preparing", slot


def _parked_wait(state, now):
    word, ended = state["state"], state.get("finished_at")
    if word == "queued":
        # retry_slot.released keeps the receipt queued even while outside the queue.
        if state.get("slot_waiting") is False and (wait := _retry_mark(state)):
            since = wait.get("since")
            if record.finite_number(since) and since < _worker_birth(state, now):
                return "waiting", None
            return "model retry", since
        return _slot_wait(state, now)[:2]
    if word == "stalled":
        stalls = state.get("stalls")
        last = stalls[-1] if isinstance(stalls, list) and stalls else None
        return "stalled", last.get("time") if isinstance(last, dict) else None
    if word == "waiting_login":
        if state.get("login_back_at"):
            return "waiting to resume", state["login_back_at"]
        return "waiting for login", ended
    if word == "exhausted":
        return "waiting for reviewer", ended
    if word == "error":
        return "waiting to retry", ended
    return "waiting for a merge", ended


def _continuous_wait(since, after, peers, held):
    # A peer rechecked even on the same tree starts a new interval. A peer
    # already gone when the verdict arrived never interrupted this one.
    if not record.finite_number(since) or not after.keys() <= peers.keys():
        return False
    # A peer's prerequisites can change its place or release it for delivery.
    for name, (other, member) in peers.items():
        if name in held or (name not in after and member):
            at = other.get("verdict_at")
        elif not record.not_ended(other):
            at = other.get("finished_at")
        else:
            return False
        if not record.finite_number(at) or not 0 < at <= since:
            return False
    return True


def verdict_task(state, run, now, peers=None, order=None):
    """A verdict can outlive the reason it is waiting."""
    from . import land, status
    now = time.time() if now is None else now
    wait, since = state["waiting_on"], state.get("verdict_at")
    reason = "waiting for a fix" if "fix" in wait else "waiting to merge"
    if wait.get("after") and (land.green_delivery(wait) or land.red_stack(wait)):
        with check_activity._optional():
            if (isinstance(wait["after"], dict) and status._valid_line(wait["line"])
                    and run and land.member(state)):
                if peers is None:
                    peers = status.dependencies(wait, run)
                held = status.blockers(state, run, peers, order)
                if held:
                    reason = ("waiting for an earlier change" if len(held) == 1
                              else f"waiting for {len(held)} earlier changes")
                if _continuous_wait(since, wait["after"], peers, held):
                    return Task(2, "waiting", run, reason, since, now)
        since = None
    return Task(2, "waiting", run, reason, since, now)


def task_projection(state, now=None, run_dir=None):
    """One Task for the bar and listings, or None when the run is no longer in flight."""
    from . import gate, watch   # here, not at the top: watch imports this module
    if not isinstance(state, dict):
        return None
    now = time.time() if now is None else now
    run = Path(run_dir).name if run_dir is not None else record.text(state, "run_id")
    word, ended = state.get("state"), state.get("finished_at")

    def check_task(check, stage=2, born=0):
        if check is None:
            return
        if check is check_activity.SUSPENDED:
            return Task(stage, "waiting", run, "tests suspended")
        waiting = isinstance(check, check_activity.Waiting)
        reason, since = (check.reason or gate.GATE_WAIT, check.since) if waiting else check
        task = Task(stage, "waiting" if waiting else "moving", run, reason,
                    None if since < born else since, now)
        task.machine = getattr(check, "machine", None)
        return task

    def held_task(entries=None):
        if run_dir is not None and (hold := check_activity.suite_hold(run, state, now, entries)):
            task = Task(2, "waiting", run, gate.GATE_WAIT, hold[0], now)
            task.hold_until = hold[1]
            return task

    owed = behind.for_run(run, state) if run_dir is not None else None
    suite = owed and check_task(check_activity.running_behind(run_dir, state, owed))
    if suite and suite[1] == "moving":
        return suite
    if transitions.landing_line(state):
        line = state["waiting_on"]
        if "fix" in line or "land" in line:
            return verdict_task(state, run, now)
        if run_dir is not None and (check := check_task(check_activity.running(run_dir, state))):
            return check
        return held_task() or Task(2, "waiting", run, "waiting to land",
                                   state.get("line_since", line.get("joined")), now)
    if word == "running":
        born = _worker_birth(state, now)
        stage = task_stage(state)
        # A running piece outranks a sibling's gate wait. A join or a suspended
        # piece leaves the worker's more specific wait and its start visible.
        check = check_activity.running_worker(run_dir, state) if run_dir is not None else None
        joining = isinstance(check, check_activity.Joining)
        if check is not None and check is not check_activity.SUSPENDED and not joining:
            return check_task(check, stage, born)
        wait = _worker_wait(state, now)
        if not wait and joining:
            wait = "waiting for tests", check.since
        if not wait and check is check_activity.SUSPENDED:
            return check_task(check, stage, born)
        if wait and record.finite_number(wait[1]) and wait[1] < born:
            wait = "waiting", None
        reason, since = wait or _working_step(state, born, now)
        return Task(stage, "waiting" if wait else "moving", run, reason, since, now)
    if transitions.going(state, now=now):
        stage = task_stage(state)
        if word == "queued" and state.get("slot_waiting") is not False:
            reason, since, note = _slot_wait(state, now)
            task = Task(stage, "waiting", run, reason, since, now)
            task.slot_note = note
            return task
        if transitions.exhausted_wait(state) == "window":
            return Task(stage, "spent", run, "usage exhausted", ended, now)
        return Task(stage, "waiting", run, *_parked_wait(state, now), now)
    if run_dir is not None and word != "stopped" and watch.awaiting_live(state, now=now):
        try:
            probe = watch.verifying(run_dir, state)
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):
            probe = None
        if probe:
            reason = "checking deployment" if probe.kind == "deployed" else "checking health"
            since = probe.started_at
            if not record.finite_number(since) or since < ended:
                since = None
            return Task(2, "moving", run, reason, since, now)
        since = ended
        if state.get("deployed"):
            deployed = state.get("deployed_at")
            if not state.get("deployed_passed"):
                # deployed_at is the first success. A later failure has no recorded start.
                since = ended if deployed is None else None
                return Task(2, "waiting", run, "waiting for deployment", since, now)
            since = deployed if record.finite_number(deployed) and deployed >= ended else None
        return Task(2, "waiting", run, "waiting for health", since, now)
    if owed:
        if suite:
            return suite
        _, merge = min(owed, key=lambda entry: entry[1]["at"])
        failed = merge.get("failed_at")
        if record.finite_number(failed) and failed > 0 and merge["at"] <= failed <= now:
            return Task(2, "waiting", run, "waiting for suite retry", failed, now)
        return held_task(owed) or Task(2, "waiting", run, "waiting for suite", merge["at"], now)
    return None


class Task(tuple):
    """Still (stage, activity) for comparisons and unpacking, with the run and its current interval."""

    def __new__(cls, stage, state, run, reason=None, since=None, now=None):
        task = super().__new__(cls, (stage, state))
        task.run = run
        task.reason = reason or state
        task.since = since if record.finite_number(since) and 0 < since <= now else None
        try:
            task.age = terminal.format_age(now - since) if task.since is not None else None
        except (record.StopRequested, gitcall.Stopped):
            raise
        except Exception:
            task.age = None  # The listing still needs the activity even if the age cannot be drawn.
        return task

    def __getnewargs__(self):
        return (*self, self.run)      # pickled whole: the warm server's read (`warm`)


def seat_tasks(name, records=None, now=None):
    """`own_tasks` of the runs among `records` that seat launched."""
    records = seat_records(name) if records is None else records
    return own_tasks(transitions.runs_by_seat(records).get(name, []), now)


@look.one_look()
def own_tasks(mine, now=None):
    """Each task in flight among a seat's own runs, as (stage, state), furthest behind first: its
    stage 0, 1 or 2 (`STEPS`), and `moving` while a model or ak works on it, `spent` while every
    model it may go on with is out of usage, `waiting` while it waits -- for a slot, behind an
    older change, for a login, for its turn in the line, for the suite or the live check.
    Only outstanding checks keep a merged task in flight."""
    now = time.time() if now is None else now
    found = []
    if isinstance(mine, (tuple, list)) and len(mine) > 1:
        for run_dir, state in mine:
            look.keep(("task record", run_dir), state)
    for run_dir, state in mine:
        projected = task_projection(state, now=now, run_dir=run_dir)
        if projected is not None:
            found.append(projected)
    return ordered_tasks(found)


def ordered_tasks(tasks):
    tasks = sorted(tasks, key=lambda task: (task[0], task[1] == "waiting"))
    check_activity.distinguish(tasks)
    return tasks


def _paint(text, kind, tmux=False):
    """`text` in `kind`'s colour, as `terminal.styled` draws it, or as tmux text."""
    if not tmux:
        return terminal.styled(text, kind)
    return f"#[fg=#{terminal.colour(kind, tmux)}]{orch.tmux_text(text)}#[default]" if text else ""


def grow_line(clock, row, line, span, moving, counted=None):
    """Move `span` of a seat's `line` on screen `row` by `moving` (its cells to their animations
    and when still), and its count with it, counting up from `counted` (motion.counting)."""
    written = terminal.cell_texts(line)
    plain = "".join(terminal.ANSI.sub("", text)[0] for text in written)     # a letter a cell
    animations, until = moving(written[span])
    clock.span(row, terminal.cells("".join(written[:span.start])) + 1, animations, until)
    # the last that reads so: a past session's project may be named `lesson 3 of 8`
    if count := re.search(r".*(?<!\S)(\d+ of \d+)(?!\S)", plain):
        cells = written[count.start(1):count.end(1)]
        clock.span(row, terminal.cells(plain[:count.start(1)]) + 1, *(
            # before its line it is a column of its own, which it starts; after it, it ends the row
            motion.counting(cells, *counted, left=count.start(1) < span.start) if counted else
            ([lambda now, text=text: text for text in cells], until)))


def line_at(line):
    """Slice of `terminal.cell_texts` holding the rendered progress line, before highlighting:
    a row ends in it, or on the past screen in its count and more.

    Its coloured spans distinguish it from completion prose holding the same glyphs.
    """
    count = r" (?:\033\[[\d;]+m)?\d+ of \d+"
    match = re.search(rf"(?:\033\[[\d;]+m[━╸=─-]+\033\[0m)+(?=$|{count})", line)
    if match:
        start = len(terminal.cell_texts(line[:match.start()]))
        return slice(start, start + len(terminal.cell_texts(match.group())))


def tips(line):
    """Plain-text offset of the rendered progress tip, if one breathes.

    Read its working-colour span before highlighting: draft glyphs are plain.  Every full cell
    shares the tip's colour, so only the last one breathes.
    """
    if terminal.colour_depth() <= 8:
        return []
    tip = max(line.rfind(terminal.styled(char, "working")) for char in ("━", "╸"))
    return [len(terminal.ANSI.sub("", line[:tip]))] if tip >= 0 else []


def squares(tasks, room=float("inf"), tmux=False, most=None):
    """`tasks` (`seat_tasks`) drawn in `room` cells, `most` of them at the most: three squares
    each, two cells apart, the stages it has reached filled -- in working's colour while it
    moves, out of usage's while it waits for usage, dim while it waits on anything else -- and
    the rest dim and empty; those not drawn
    counted, `+3`.  No colour: the shapes alone; no UTF-8: `#--`.  `tmux` draws it as tmux
    text."""
    full, empty = "■□" if terminal.utf8() else "#-"
    kinds = {"moving": "working", "spent": "out of usage", "waiting": "dim"}
    # a group takes five cells with its gutter, the count of the rest as many as its digits
    fit = len(tasks[:most])
    while fit and 5 * fit - 2 + (len(f"  +{len(tasks) - fit}") if fit < len(tasks) else 0) > room:
        fit -= 1
    drawn = [_paint(full * (stage + 1), kinds[state], tmux)
             + _paint(empty * (2 - stage), "dim", tmux) for stage, state in tasks[:fit]]
    rest = len(tasks) - fit
    return "  ".join(drawn + ([_paint(f"+{rest}", "dim", tmux)] if rest else []))


def stand_in_main(selection, cfg=None):
    """The main a seat will return to, named in full on the menu and by key in orch list."""
    main = selection and selection.get("back_to")
    if not isinstance(main, str) or not main or main == selection["orchestrator"]:
        return ""
    return config.model_name(cfg, main) if cfg is not None else main


def running_for(runs, main, room=None):
    if not main:
        return runs
    lead = f"{runs} {ROLE_MARKS[not terminal.utf8()][4]} for "
    if room is None:
        return lead + main
    left = room - terminal.cells(lead)
    return lead + terminal.cut(main, left) if left > 0 else runs


def seat_crew(cfg, selection):
    """(who builds, who reviews) a seat's work, from its saved selection: its workers; its
    reviewers, else its workers, each named at the efforts ticked for it there, one of which
    a run draws, weakest first, else at the one it runs that role at (`config.model_at`).
    A seat whose orchestrator builds alone names no builder, and nothing
    says so: no `build` is the seat itself building (the owner's word of 21 Oct 2026).  No
    selection: nobody."""
    if not selection:
        return [], []
    workers = list(selection.get("workers") or [])

    def named(role, models):
        ticked = role_choices.ticks(selection, role)
        return [config.model_said(cfg, model, " + ".join(ticked[model])) if model in ticked
                else config.model_at(cfg, selection, model, role) for model in models]
    return named("executor", workers), named("reviewer", selection.get("reviewers", workers))


def crew(info, room=None):
    """`build: Opus 5.5 xhigh, 4 Carbon high   review: 6.1 Sol max`: each role, then who is in it
    at the effort they run it at (`seat_crew`), all muted, as the row's orchestrator is; one
    `build and review:` where both hold the same, and a model in both of two lists that differ
    named in each (the owner, 20 Nov 2026, asked whether it should get a group of its own: "Keep
    as built").  Never the orchestrator: its row names it.  The
    owner, 17 Nov 2026: "we name the orch double, and name it explicitely which is not needed",
    "it should be the other way around, role and what models are in this role".  Nothing where
    nobody is beside the orchestrator.  Cut to `room` cells where given."""
    builds, reviews = info.get("crew") or ((), ())
    roles = ((("build and review", builds),) if set(builds) == set(reviews)
             else (("build", builds), ("review", reviews)))
    text = "   ".join(f"{role}: " + ", ".join(map(terminal.plain, models))
                       for role, models in roles if models)
    if not text:
        return ""
    return terminal.styled(text if room is None else terminal.cut(text, room, spaced=True), "muted")


def top_names(widths, layout):
    """Where the two lines at the top start and the cells they keep there for a name: the rows'
    names' column, on a phone two cells in, and as wide as the longest name or model that leaves
    a list nine, so what they say of any row or meter starts in one column."""
    at = 2 if layout < 60 else widths["names"]
    return at, min(widths["left"], max(0, layout - at - 19))


def listed(models, room):
    """`models` in `room` cells, each whole and those not named counted, `Opus 5.5 max, 4 Neon  +2`;
    the first alone is cut."""
    fit, rest = len(models), ""
    while fit > 1 and terminal.cells(", ".join(models[:fit]) + rest) > room:
        fit -= 1
        rest = f"  +{len(models) - fit}"
    return terminal.cut(", ".join(models[:fit]), max(0, room - len(rest))) + rest


def crew_lines(info, widths, room):
    """The lit row's two lines under the usage (two blank lines for none): name bold, `build`
    dim, builders muted; own model (`_orchestrator`) muted, `review` dim, reviewers muted, in
    `room`, the window's past the layout's too: nothing stands beside them there.  A framed menu
    always keeps them free, so nothing jumps (the owner, 25 Dec 2026)."""
    if not info:
        return ["", ""]
    at, left = top_names(widths, room)
    indent, rest = " " * at, room - at - 10         # beside `  review  `
    builds, reviews = info.get("crew") or ((), ())
    name = "" if "born" in info else terminal.cut(info["name"], min(left, 24))
    rows = [(_styled_cell(name, left, "bold"), "build", builds),
            (_styled_cell(_orchestrator(info, left), left, "muted"), "review", reviews)]
    return [(indent + head + (
        "  " + _styled_cell(role, 6, "dim") + "  "
        + terminal.styled(listed([*map(terminal.plain, models)], rest - left), "muted")
        if models and rest > left else "")).rstrip()
        for head, role, models in rows]


def silent_for_run(run_dir, state, now=None):
    """`2h` when a running run has had no write for more than an hour, else None.

    A run in `running` whose directory under ~/.agentkit/runs/<id> has had no write
    for more than an hour is stuck in one step. The age is the newest file under the
    run directory, whatever the step. Under an hour nothing changes.
    """
    if state.get("state") not in record.ACTIVE:
        return None
    at = time.time() if now is None else now
    # its record and its log are written as it goes: either within the hour is a newest file
    # within it, and the walk through every file it holds -- a twentieth of a second for a
    # busy run, on every read of the menu -- is left for one that went quiet
    for name in ("run.json", "log.txt"):
        try:
            if at - (Path(run_dir) / name).stat().st_mtime <= 3600:
                return None
        except OSError:
            continue
    try:
        from . import watch as _watch
        kept = _WALKED.get(os.fspath(run_dir))
        if kept is None or time.monotonic() - kept[0] >= WALK_EVERY:
            kept = _WALKED[os.fspath(run_dir)] = (time.monotonic(),
                                                  _watch.run_last_write(Path(run_dir)))
        newest = kept[1]
    except (OSError, ValueError, AttributeError):
        newest = 0.0
    if not newest:
        try:
            newest = record.read_state(Path(run_dir)).get("started_at") or 0
        except (OSError, ValueError, AttributeError):
            newest = 0
    try:
        newest = float(newest)
    except (TypeError, ValueError):
        return None
    if not newest or at - newest <= 3600:
        return None
    return terminal.format_age(at - newest)


def v5o_needs_look(state, all_states=None, index=None, now=None):
    """Whether an ending is still his: unreplaced, unacknowledged and this week's.

    Five endings are his -- a FAIL, an unscheduled error, a `blocked`, an interruption
    and a PASS nobody merged -- and so is an `exhausted` run the tick cannot resume
    (`transitions.exhausted_wait`), which is no ending: told or old, it stays unfinished
    -- and the seat's own word would call it recovering -- until `ak run resume` or
    `ak run stop`, unless a later merged run replaced it. Nothing else is, and only
    while nobody else has it. A run parked `exhausted` on a window or a dead reviewer,
    or `stalled`, is the
    tick's to take on when the window refills, the reviewer is back or the stall
    is recovered, an error with a scheduled retry is the tick's the same way, and
    a `queued` or `running` one is nobody's problem yet. An
    ending older than gc.GC_AGE has aged out and counts for nobody, acknowledged
    or not; `ak run status` still lists it.

    An ending handed back to the seat that launched it is that orchestrator's from then on,
    and one waiting for that seat's next quiet prompt is about to be: neither is his, so
    neither is in a tally.

    `index` is a `transitions.supersession_index` over the same states: pass it when testing
    many runs so one draw scans the records once instead of once per run per seat.
    """
    from . import gc
    if state.get("recovery_acknowledged_at"):
        return False
    if state.get("state") in ("error", "exhausted") and transitions.going(state, now=now):
        return False  # the tick owns its retry or its resume; nothing here needs him
    if state.get("state") == "exhausted":
        # no ending: a hand-back or its age settles nothing, but a later merged
        # run does -- the work is done, elsewhere. Without the records that
        # replacement cannot be read, and the run stays his.
        if index is not None:
            if transitions.is_superseded(state, None, index, merged_only=True):
                return False
        elif all_states is not None and transitions.is_superseded(state, all_states,
                                                           merged_only=True):
            return False
        return True
    if state.get("handed_back") or state.get("handback_pending"):
        return False
    if state.get("merged"):
        return False
    if state.get("state") not in (*record.FAILED, "interrupted", "pass"):
        return False
    at = time.time() if now is None else now
    ended = (state.get("finished_at") or state.get("interrupted_at")
             or state.get("started_at"))
    # Only a date we can read ages an ending out; an undated record stays his.
    if record.finite_number(ended) and at - ended > gc.GC_AGE:
        return False
    if index is not None:
        if transitions.is_superseded(state, None, index):
            return False
    elif all_states is not None and transitions.is_superseded(state, all_states):
        return False
    if state.get("state") == "pass":
        return bool(state.get("repo")) and not (state.get("no_merge") or state.get("review_pr")
                                                or state.get("review_posted"))
    return True


def v5o_seat_info(cfg, number, session, records, silent_map, jobs_cache, now, index=None,
                  run_numbers=None, look=True, mine=None):
    """What one offered seat's row says (`seat_cells`) and opens: the text the owner left unsent
    (`detail`), and who builds and reviews (`crew_lines`).

    The word is `watch.session_state`'s and no screen's own: `working`, `needs you` or
    `done`. Its progress is `seat_progress`' -- its plan, else its unfinished jobs.
    Every seat `orch.listing` offers gets a row: the ones tmux holds, and the ones only their
    record does -- a seat whose tmux instance is gone keeps its row and its number opens the
    conversation where it stopped.
    Seats with nothing to resume into never reach `found`. `jobs_cache` and `run_numbers`
    are kept for callers that still hand them down; `seat_progress` reads the jobs itself and
    gone seats name their own number now.  `mine` is the runs each seat launched, by its name
    now, so a pass over every seat reads every run once (`transitions.runs_by_seat`).
    """
    name = session["name"]
    own = (transitions.runs_by_seat(records) if mine is None else mine).get(name, [])
    found = seat_row_state(cfg, session, look=look, records=records, mine=own, now=now,
                           number=number, run_numbers=run_numbers, index=index, silent=silent_map)
    selection = selection_of(cfg, name)
    orchestrator = selection["orchestrator"] if selection else "-"
    shown = config.model_at(cfg, selection, orchestrator, "orchestrator")
    done, total = seat_progress(name)
    bar = (done, total) if total > 0 else None
    word = found["word"]
    back = found.get("resumes_at") if word == "out of usage" else None
    return {"number": str(number), "name": name, "session": session, "back": back,
            "crew": seat_crew(cfg, selection), "first": config.seat_first(selection),
            "paused": config.seat_paused(selection), "tasks": own_tasks(own, now),
            "count": word, "orchestrator": shown, "worker": shown,
            "model": config.model_name(cfg, orchestrator),
            "main": stand_in_main(selection, cfg),
            "unsent": found.get("unsent"), "bar": bar,
            "word": word, "since": found["since"], "repo": session.get("repo")}


class Folds:
    """What `v5o_groups` folds out of every run -- the replacements by title and branch
    (`transitions.supersession_index`), each seat's runs (`transitions.runs_by_seat`) and the
    silent ones (`silent_for_run`) -- worked out from the open runs alone, equal to folding them
    all.

    It hides that the runs at rest at the last full read (`open_runs.Reader`) are folded once and
    kept, their entries under each key they are listed under and their runs by the name each was
    launched from, so a read folds only its other runs, resolves every name again, a rename showing
    on that very read, and merges the two in the order a whole fold has, never adding to a kept
    list; and that a pass over the records of
    the read before it, with no read since, gets that read's answers.  Records no read of the
    screen's gave out are folded whole.  Nothing it keeps is changed after: two threads asking at
    once each get a whole answer.
    """

    def __init__(self):
        self.kept = None, {}, {}, {}, frozenset()   # rest, index, `_tagged`, runs by name, NaN keys
        self.last = None, None         # a read's `open_runs.Reader.split` and its answers

    def of(self, records, now):
        """(supersession_index, runs_by_seat, {run name: its silence}) of `records`."""
        split = _RUN_RECORDS.reader.split if _RUN_RECORDS is not None else (None,)
        if split[0] is not records:
            return (transitions.supersession_index(records), transitions.runs_by_seat(records),
                    _silent(records, now))
        last = self.last
        if last[0] is split:
            return last[1]
        _, rest, moving = split
        kept = self.kept
        if kept[0] is not rest:
            tagged = _tagged(rest)
            nan_keys = frozenset(key for key, entries in tagged.items() if _has_nan(entries))
            kept = self.kept = (rest, {key: [entry for _, entry in entries]
                                       for key, entries in tagged.items()},
                                tagged, _named(rest), nan_keys)
        _, index, tagged, named, nan_keys = kept
        index = dict(index)
        for key, entries in _tagged(moving).items():
            base = tagged.get(key, ())
            if key in nan_keys or _has_nan(entries):
                # NaN breaks total ordering, so replay `supersession_index`'s sort in name order.
                merged = [entry for _, entry in sorted((*base, *entries), key=lambda item: item[0])]
                merged.sort(key=lambda entry: entry[0], reverse=True)
                index[key] = merged
            else:
                index[key] = [entry for _, entry in heapq.merge(base, entries, key=_newest)]
        lists, resolved = {}, {}
        for source in (named, _named(moving)):
            for name, runs in source.items():
                if name not in resolved:
                    try:
                        resolved[name] = config.resolve_session(name)
                    except config.Error:
                        resolved[name] = None
                if (seat := resolved[name]) is not None:
                    lists.setdefault(seat, []).append(runs)
        # a run at rest is never active, so only the others can be silent (`silent_for_run`)
        answers = index, {seat: _in_order(*runs) for seat, runs in lists.items()}, _silent(moving, now)
        self.last = split, answers
        return answers


def _has_nan(entries):
    return any(isinstance(entry[0], float) and math.isnan(entry[0]) for _, entry in entries)


def _tagged(runs):
    """`transitions.supersession_index` of those runs, each entry with its run's name, in that
    index's order (`_newest`)."""
    tagged = {}
    for run in runs:
        for key, (entry,) in transitions.supersession_index((run,)).items():
            tagged.setdefault(key, []).append((run[0].name, entry))
    for entries in tagged.values():
        entries.sort(key=lambda item: item[1][0], reverse=True)
    return tagged


def _newest(tagged):
    """The order of a `supersession_index` list: newest first, then as `records` has them, which is
    by name (`_in_order`)."""
    name, (when, *_) = tagged
    return -when, name


def _named(runs):
    """Those runs under the name each was launched from (`transitions.launched_name`), in order."""
    named = {}
    for run in runs:
        name = transitions.launched_name(run[1])
        if name is not None:
            named.setdefault(name, []).append(run)
    return named


def _in_order(*lists):
    """The runs of lists each in a read's order, in that order: by name, as `open_runs` lists the
    run directories under the one parent; one list alone is itself."""
    lists = [runs for runs in lists if runs]
    return lists[0] if len(lists) == 1 else list(heapq.merge(*lists, key=lambda run: run[0].name))


def _silent(runs, now):
    """{run name: its silence} of those runs silent for over an hour (`silent_for_run`)."""
    silent = {}
    for run_dir, state in runs:
        age = silent_for_run(run_dir, state, now=now)
        if age:
            silent[run_dir.name] = age
    return silent


FOLDS = Folds()


def _closed_seats(found):
    """Names of owner-stopped, exited and record-only seats."""
    return {s["name"] for s in found if s.get("closed") or any(s.get(key) for key in orch.CLOSED)}


@look.one_look()
def v5o_groups(cfg, found, records=None, now=None, look=True, kept=None, files=None,
               looked=None, stamped=None, only=None, unvisited=None):
    """The projects and their seats, in the order their numbers go (`orch.numbered`).

    A project is a checkout under ~/code, or agentkit's own at ~/agentkit -- one of
    `orch.checkouts()` -- and a seat is filed under the one its repo *is* (`orch.checkout_of`):
    the one `ak orch project` filed it under, else the project most of its runs vote for, a
    queued run's included (`handback.join_session_project`), whether it works in one checkout or
    across them from ~/code. Only a seat nobody filed and none of whose runs votes files under
    the fallback heading.
    A run makes no project and no row: no worktree, no throwaway repo under
    ~/.agentkit/tmp and no run id is ever a heading. A project with no offered seat is not
    listed, whatever its AGENTS.md says; one whose AGENTS.md names its feature switches carries
    `switches`, its rows as `switches` has them ([] for None).

    `found` is what `orch.listing` offers -- live seats and gone ones with a
    conversation to resume into -- in its order, so every seat's number is its place on the
    screen; a seat the owner stopped (`closed`, `orch.ghost`) comes after them, numbered on
    the past screen (`show_past`), and has no row under its project.

    `kept`, a screen's own between its reads, holds each seat's row as a read decided it, with the
    stamp it was decided from (`stamps`, over `files`, `seat_file_stats` taken before anything
    the read decides from) and when, on time.monotonic: a read without `look` draws
    it again while the stamp is the same and it is younger than `open_runs.CEILING`, so the
    seats whose inputs did not change cost a read next to nothing (the owner, 2 Nov 2026), and
    what the stamp misses -- the clock, other seats' runs, the meters -- is a minute late at most.
    Ages are drawn from `since`, so a kept row still ages on screen; only `Live.put` changes a row
    once made, so every read's list is its own.
    """
    at = time.time() if now is None else now
    records = run_records() if records is None else records
    if not isinstance(records, list):
        records = list(records)
    index, mine, silent_map = FOLDS.of(records, at)
    if looked is not None and look:
        # Background look pass (`Live._look`): announce seats without computing discarded row layout,
        # and reuse unchanged gone seats (which have no tmux pane) up to open_runs.CEILING.
        clock, next_looked = time.monotonic(), {}
        for number, session in enumerate(found, 1):
            if session.get("closed"):
                continue
            name = session["name"]
            if only is not None and name not in only:
                continue
            if unvisited is not None:
                unvisited.discard(name)
            gone = any(session.get(key) for key in orch.CLOSED) and not session.get("exited")
            stamp = stamped.get(name) if gone and stamped else None
            prev = looked.get(name) if gone else None
            if (stamp is not None and prev is not None and prev[0] == stamp
                    and clock - prev[1] < open_runs.CEILING):
                next_looked[name] = prev
                continue
            try:
                if session.get("exited") and orch.on_own_server(session):
                    # The pane can restart while this pass waits. Only its number still belongs to it.
                    seat_row_state(cfg, session, number=number, recheck=True)
                else:
                    seat_row_state(cfg, session, records=records, mine=mine.get(name, []),
                                   now=at, number=number, index=index, silent=silent_map)
            except (config.Error, OSError, ValueError, TypeError, KeyError):
                if only is None:
                    raise
                continue    # one failed opening must not skip remaining openings in the pass
            if stamp is not None:
                next_looked[name] = stamp, clock
        if only is None:
            looked.clear()
            looked.update(next_looked)
        else:
            # Focused pass: drop opened seats from the gone-seat cache without evicting others.
            for name in only:
                if name in next_looked:
                    looked[name] = next_looked[name]
                else:
                    looked.pop(name, None)
        return [], [], 0, silent_map
    jobs_cache = {}
    infos = []
    keeping = kept is not None and not look
    if keeping and files is None:
        # stat'ed after `found` was listed: a write between shows a minute late at most, which
        # is why `rows` stats them first
        files = seat_file_stats()
    stamped = stamps(cfg, found, mine, files) if keeping else {}
    clock, held = time.monotonic(), {}
    for number, session in enumerate(found, 1):
        if session.get("closed"):
            continue          # stopped: numbered after every seat with a row, on the past screen
        stamp, row = stamped.get(session["name"]), kept.get(session["name"]) if keeping else None
        if row is None or row[0] != stamp or clock - row[2] >= open_runs.CEILING:
            row = stamp, v5o_seat_info(cfg, number, session, records, silent_map, jobs_cache,
                                       at, index, None, look, mine), clock
        held[session["name"]] = row
        infos.append(row[1])
    if keeping:
        kept.clear()
        kept.update(held)          # a seat no longer listed, or listed by a new name, goes
    stands = orch.listed()       # ~/code looked at once a read
    groups = by_project(infos, stands)
    for checkout in orch.checkouts(stands=stands):     # a project with no seat shown has no heading
        if str(checkout) in groups and switches_command(checkout):
            groups[str(checkout)]["switches"] = switches(checkout) or []
    return tallied(list(groups.values()), infos, silent_map)    # each where its first seat is


def seat_file_stats():
    """{(seat, file): its stat} for every file of a seat under STATE (`config.seat_file_owner`)."""
    try:
        listed = sorted(parsed.read(config.STATE, os.listdir))
    except OSError:
        return {}
    state, found = os.fspath(config.STATE), {}
    for entry in listed:
        owner = config.seat_file_owner(entry)
        if owner:
            try:
                info = os.stat(os.path.join(state, entry))  # no Path: a read stats every file
            except OSError:
                continue
            found[owner[1], entry] = info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size
    return found


def _config_stamp(cfg):
    """Immutable snapshot of `cfg` for `stamps`: avoids aliasing a dict edited in place, without
    recursion or decimal string conversion of large integers."""
    tokens, stack = [], [cfg]
    while stack:
        value = stack.pop()
        kind = type(value)
        if isinstance(value, dict):
            tokens.append((kind, len(value)))
            for key, item in reversed(value.items()):
                stack.append(item)
                stack.append(key)
        elif isinstance(value, (list, tuple)):
            tokens.append((kind, len(value)))
            stack.extend(reversed(value))
        elif isinstance(value, config.ExactFloat):
            tokens.append((kind, value.raw))
        elif isinstance(value, float):
            tokens.append((kind, repr(value)))
        elif isinstance(value, set):
            tokens.append((kind, frozenset(value)))
        else:
            tokens.append((kind, value))
    return tuple(tokens)


def stamps(cfg, found, mine, files):
    """Each listed seat's stamp of what its row is decided from (`v5o_groups`): its number and
    listing, its runs (`mine`), the config as it reads now and what the tick last found of logins
    and of its stalls, `files`' stats of its own under every name that leads to it
    (`config.session_aliases`), and its record as its row reads it, whose stat can stand while its
    words move (`watch.seat_read`)."""
    from . import watch   # here, not at the top: watch imports this module
    leads, own = config.session_aliases(), {}
    for (name, entry), stat in files.items():
        own.setdefault(leads.get(name, name), []).append((entry, stat))
    saved = look.once("watch state", watch.load_state)
    # Children start and exit without touching run.json. Never reuse their seat's row.
    if owed := behind.pending():
        for name, runs in mine.items():
            if any(d.name in owed and behind.for_run(d.name, state) for d, state in runs):
                own.setdefault(name, []).append(object())
    # a snapshot, not the dict: one changed in place reads as the stamp's own otherwise
    every = (_config_stamp(cfg), saved.get("auth_out"), saved.get("gh_out"),
             saved.get("worker_tokens"))
    return {session["name"]: (every, number, dict(session), saved["stalls"].get(session["name"]),
                              tuple(mine.get(session["name"], ())),
                              tuple(own.get(session["name"], ())),
                              watch.seat_read(session["name"]))
            for number, session in enumerate(found, 1)}


def tallied(ordered, infos, silent_map):
    """`v5o_groups`' answer for those projects and rows: each project's seats that need the owner
    and its word, and the top line's count of them all."""
    for project in ordered:
        project["needing"] = sum(1 for info in project["seats"] if info["word"] == "needs you")
        project["has_needs"] = bool(project["needing"])
        project["word"] = rollup([info["word"] for info in project["seats"]])
    # The top line counts the seats whose word is `needs you`, each once, and says so once.
    return ordered, infos, sum(project["needing"] for project in ordered), silent_map


def by_project(infos, stands, unfiled=UNFILED):
    """Seat rows grouped by the checkout each one's repo is, so a project can never be listed
    twice and a run can never make one: {str(checkout) or None: {"name", "checkout", "seats"}},
    each project where its first seat is, the seats under none headed `unfiled`.  `stands` is
    what `orch.listed` answered for the read asking."""
    groups, homes = {}, {}
    for info in infos:
        repo = info["repo"]
        if repo not in homes:
            homes[repo] = orch.checkout_of(repo, stands=stands)
        checkout = homes[repo]
        groups.setdefault(str(checkout) if checkout else None,
                          {"name": orch.project_name(checkout, unfiled), "seats": [],
                           "checkout": checkout})["seats"].append(info)
    return groups


def project_pages(projects, room, apart=True, opens={}):
    """`projects`, (heading, blocks) each in order, a block one seat's lines, each line with its
    seat's name, in pages of `room` lines, the main screen's and the past screen's alike: a
    blank line between two projects on a page where `apart`, as on the screen that holds them
    all.  A page keeps free the most lines a seat on it can show, `opens` by name,
    so one seat asking at length takes lines from its own page only."""
    # Seat blocks packed whole under their project header, so a seat's lines never split
    # across pages: one taller than a page under its header is cut to it, as the highlight
    # shows only a seat's first page. A screen without room for a row and a line under it
    # falls back to bare line splits so tiny screens still fit.
    pages, cur, cur_header, kept = [], [], None, 0
    for header, own in projects:
        for block in own or [[]]:     # a heading with no seat under it still has its place
            need = (block if cur and cur_header == header else
                    [("", None)] * (bool(cur) and apart) + [header] + block)
            own_opens = opens.get(block[0][1], 0) if block else 0
            if cur and len(cur) + len(need) + max(kept, own_opens) > room:
                pages.append(cur)
                cur, cur_header, kept = [], None, 0
                need = [header] + block
            if len(need) > room:
                pages.append([header])
                for i in range(0, len(block), room):
                    pages.append(block[i:i + room])
                cur_header = header
                continue
            cur.extend(need)
            cur_header, kept = header, max(kept, own_opens)
    if cur:
        pages.append(cur)
    return pages


def v5o_header(project, term_width, lit=False):
    """`<project>`, the checkout's basename in bold; the seats filed under none have a dim one,
    which is no project.

    How many need the owner is said by their rows.  A project naming its feature switches says
    how many are hidden -- off for everyone -- dim at the right, `23 hidden features`, and is a
    row: flush left, it has its mark after its name, so nothing moves as it is `lit`.
    """
    room = terminal.layout_width(term_width)
    hidden = sum(1 for row in project.get("switches", ()) if not row.get("everyone"))
    count = f"{hidden} hidden feature{'' if hidden == 1 else 's'}" if hidden else ""
    if terminal.cells(count) > room - 5:  # mark, name and gap must fit beside the whole count
        count = ""
    name = terminal.cut(project["name"],
                        room - 2 - (terminal.cells(count) + 2 if count else 0))
    gap = room - 2 - terminal.cells(name) - terminal.cells(count)
    return (terminal.styled(name, "bold" if project.get("checkout") else "dim")
            + (f" {terminal.here()}" if lit else "  " if count else "")
            + (" " * gap + terminal.styled(count, "dim") if count else ""))


def _styled_cell(plain_text, width, kind=None, right=False):
    """Cut, then style, then pad: pads land outside escapes, so lines rstrip clean."""
    cut_text = terminal.cut(plain_text, width)
    styled = terminal.styled(cut_text, kind) if kind else cut_text
    space = " " * max(0, width - terminal.cells(styled))
    return space + styled if right else styled + space


def back_at(when, now=None):
    """When a seat out of usage comes back, in the reader's own time: `19:20` today, `Fri 19:20`
    within the week, `23 Oct` past it; "" for no moment, or one the clock cannot hold, so a bad
    reading never stops a screen drawing."""
    now = time.time() if now is None else now
    if not isinstance(when, (int, float)) or isinstance(when, bool):
        return ""
    try:
        at, today = time.localtime(when), time.localtime(now)
    except (OverflowError, OSError, ValueError):
        return ""
    if when - now > 6 * 86400:
        return f"{at.tm_mday} {time.strftime('%b', at)}"
    return time.strftime("%H:%M" if at[:3] == today[:3] else "%a %H:%M", at)


def unsent_mark(text="unsent"):
    """`¶ <text>`, `* <text>` without UTF-8: what the owner left unsent, which never changes the
    word (owner, 20 Oct 2026).  Its row has the mark and `detail` shows the text."""
    return f"{'¶' if terminal.utf8() else '*'} {text}"


def progress(word, done, total, back=None):
    """The text and filled share for both the row and the seat's bar. None means no line."""
    if word not in (None, "idle", "out of usage") and (total or word in ("working", "paused")):
        return terminal.plan_progress(done, total)
    return f"back {back_at(back)}" if word == "out of usage" and back_at(back) else "", None


def last_column(word, done, total, room=8, narrow=False, tmux=False, unsent="", back=None):
    """A seat's own bar puts its line before its count, then `¶ unsent` for a draft.
    In a narrow bar the line gives way first, then the count."""
    said, share = progress(word, done, total, back)
    mark = unsent_mark() if unsent else ""
    left = room - (terminal.cells(mark) + 2 if mark else 0)
    if narrow and mark and terminal.cells(said) > left:
        said, share = "", None
    bar = (_paint(said, word, tmux) if share is None else
           terminal.counted_line(said, share, left, 0 if narrow else 8, word, tmux))
    return "  ".join(filter(None, (bar, _paint(mark, "needs you", tmux))))


def detail(info, room):
    """Below the list, in `room` cells, the highlighted seat shows `¶` and the whole text the
    owner left unsent in the needs-you colour, and nothing else (`crew_lines` shows its models at
    the top).  Never a sentence the seat, or ak about it, says: its row says its word and its
    progress, and the seat itself what it said, for the owner to open (the owner, 9 Nov 2026)."""
    if not info or not info.get("unsent"):
        return []
    return [terminal.styled(line, "needs you")
            for line in terminal.wrap(unsent_mark(info["unsent"]), room)]


TASKS, LINE = 8, 7      # the cells of a row's tasks going, `12 tasks`, and of its shortest line


def v5o_column_widths(infos, term_width):
    """A seat row's columns, sized once per draw from every row on screen so that the table never
    steps sideways between projects: how wide each is, and where it starts, from 0 (`seat_cells`).

    The owner, 25 Dec 2026: "Everything should have its place".  The state has the longest state's
    room, a draft's `¶` the middle of the three cells after the count, and the model the options'
    (`seat_options`), which stand in it on the lit row, so nothing moves or goes as a seat's state
    changes, or as a row is pointed at or pressed.  A row is one line where that holds it all, the
    options by their signs if need be; else every row is two, never some one way and some the
    other (the owner, 29 Oct 2026): its state and what follows on the second, which short of room
    loses the tasks, then the line; on the first the name is cut, then the model.
    """
    room = terminal.layout_width(term_width)
    num_w = min(max([terminal.cells(info["number"]) for info in infos] + [2]), 4)
    names = 2 + num_w + 3       # `■` is in the middle of the three cells before it
    longest = max([born_cells(info["born"]) if "born" in info else terminal.cells(info["name"])
                   for info in infos] + [1])
    name_w = min(longest, 24)
    state_w = max(terminal.cells(terminal.state_text(word)) for word in (
        *terminal.STATES, *(info["count"] for info in infos)))
    # of every seat's count, shown or not, so none moves as a seat comes to rest; in 12 a return,
    # `back Sat 22:59`, ends before the tasks
    said = [terminal.plan_progress(*(info.get("bar") or (0, 0)))[0] for info in infos]
    count_w = max([12, *map(terminal.cells, said)])
    state_w = min(state_w, max(1, room - 4 - count_w))      # never in its count's place
    after = state_w + 2 + count_w + 3 + TASKS + 2 + LINE
    runs = max([terminal.cells(_orchestrator(dict(info, main=None), room)) for info in infos] + [0])
    slot = room - (names + name_w + 2) - 2 - after      # the model's, where a row is one line
    size = sum(seat_options.rooms(slot + 1).values()) - 1
    under = slot < max(size, runs)
    if under:       # a name gives way to the model and to the options' signs, but for 8 cells
        size = max(runs, sum(seat_options.rooms(0).values()) - 1)
        name_w = min(name_w, max(8, room - names - 2 - size))
        while names + name_w + 2 >= room and name_w > 1:
            name_w -= 1
        slot = max(1, room - names - name_w - 2)
    else:
        slot = max(size, runs)
    models = names + name_w + 2
    states = max(2, min(names, room - after)) if under else models + slot + 2
    counts = states + state_w + 2
    tasks = lines = counts + count_w + 3
    if lines + TASKS + 2 + LINE <= room:
        lines += TASKS + 2
    # the two lines at the top have the model whole, a stand-in's main too, where they have room
    left = max([min(longest, 24)] + [terminal.cells(_orchestrator(info, room)) for info in infos])
    return {"room": room, "num": num_w, "name": name_w, "orch": slot, "state": state_w,
            "names": names, "models": models, "states": states, "under": under,
            "counts": counts, "tasks": tasks, "lines": lines, "left": left}


def _orchestrator(info, room):
    """Keep the running model at its effort where it fits, with its main in the space left."""
    said = info.get("orchestrator") or info.get("worker") or ""
    if terminal.cells(said) > room:
        return info.get("model", said)
    return running_for(said, info.get("main"), room)


def seat_cells(info, widths, options=None):
    """A seat's row as `placed` draws it: for each of its lines -- one, or two where `under` puts
    its state and what follows on its own -- its cells, (column, text) each in `widths`' columns.
    `options`, the lit row's, stand in its model's place, one cell before it, which their light
    covers."""
    # The owner, 21 Dec 2026, of a seat put first: "some kind of visual indication int he menu so
    # the user understands what is priority", that "just subtly idicates" it.  Its cell is kept on
    # every row, so none moves as one is put first (25 Dec 2026: "sometimes everything moves a bit
    # to the right and sometimes it doesn't").
    first = "■" if terminal.utf8() else "#"
    head = [(2, _styled_cell(info["number"], widths["num"], "dim", right=True)),
            (widths["names"] - 2, info.get("first") and terminal.styled(first, "accent")),
            (widths["names"], born_name(info["born"], widths["name"]) if "born" in info else
             terminal.cut(info["name"], widths["name"])),
            (widths["models"] - 1, options) if options else (widths["models"], terminal.styled(
                terminal.cut(_orchestrator(info, widths["orch"]), widths["orch"]), "muted"))]
    said, share = progress(info.get("word"), *(info.get("bar") or (0, 0)), back=info.get("back"))
    room, tasks, line = widths["room"], widths["tasks"], widths["lines"]
    # The owner, 17 Nov 2026: "on the menu screen, we never show the task status but just have the
    # 'x task' indicator, and then when we open the seat it shows the actual task status"
    count = len(info.get("tasks") or ()) if line > tasks else 0
    going = f"{count} task{'s' * (count != 1)}" if count else ""
    state = terminal.styled(terminal.cut(terminal.state_text(info["count"]), widths["state"]),
                            terminal.state_colour(info["count"]))
    if info.get("paused") and info["count"] == "needs you":     # paused or not, so it says both
        state += terminal.styled(f" {terminal.state_glyph('paused')}", "dim")
    last = [(widths["states"], state),
            (widths["counts"], terminal.styled(said, info.get("word") if share is None else "muted")),
            # they end in one column, whatever stands before them
            (tasks + TASKS - len(going), terminal.styled(going, "muted"))]
    if share is None or line + LINE > room:
        line = room + 2     # none, and nothing after it
    else:
        last.append((line, terminal.share_line(share, room - line, info["word"])))
    if info.get("unsent"):      # its word gives way to what is right after it
        at, end = tasks - 2, widths["counts"] + terminal.cells(said) + 2
        at, after = (at, tasks if going else line) if end <= tasks else (max(widths["lines"], end), line)
        mark = unsent_mark()
        last.append((at, terminal.styled(
            mark if at + terminal.cells(mark) + 2 <= after else mark[0], "needs you")))
    return [sorted(cell for cell in cells if cell[1])
            for cells in ((head, last) if widths["under"] else (head + last,))]


def placed(cells):
    """One line of `cells`, (column, text) from left to right, each at its column."""
    line = ""
    for at, text in cells:
        line += " " * (at - terminal.cells(line)) + text
    return line


def v5o_seat_blocks(infos, term_width, widths=None, most=None, details=None):
    """One block of lines per seat, in order, each its row (`seat_cells`) in `widths`' columns (one
    `v5o_column_widths` per draw); no rendered line keeps trailing space.
    From a pipe `details` gives each seat's lines under its row (`detail`), indented
    under the name; a block of more than `most` lines is cut to them, ending in `…`. Never cut
    inside a glyph or a colour sequence.
    """
    if widths is None:
        widths = v5o_column_widths(infos, term_width)
    room, indent = widths["room"], " " * widths["names"]
    blocks = []
    for info in infos:
        block = [line if terminal.cells(line) <= room else terminal.cut(line, room, spaced=True)
                 for line in map(placed, seat_cells(info, widths))]
        block += [indent + line for line in (details or {}).get(info["name"], [])]
        if most is not None and len(block) > max(1, most):
            # the row itself always stays: what is under it is cut, the last line ending in `…`,
            # indented after the cut since `cut` drops leading space
            keep = max(1, most)
            block = block[:1] if keep == 1 else block[:keep - 1] + [indent + terminal.cut(
                " ".join(terminal.plain(line) for line in block[keep - 1:]), room - len(indent))]
        blocks.append(block)
    return [[line.rstrip() for line in block] for block in blocks]


@look.one_look()
def draw(cfg, found, keys=KEYS, page=0, cursor=None, drawn=None, ask=None, look=True,
         records=None, groups=None, clock=None, updating=None, pointing=True, doing=None,
         fetched=None, came=(), option=None):
    """The menu at rest, and (page, pages) as drawn.

    The frame is the header (`agentkit` at the left, the clock at the right),
    one dim rule the width of the layout, then the usage grid (`grid_rows`) and the key line,
    always last. Release news sits above the projects and their seats, the needing ones first.
    Where a seat that needs the owner is on another page, the arrow that turns
    to it is amber (`page_mark`).
    A row's number is its place in the whole list, on
    whichever page it is drawn. Uses terminal.header_line, terminal.rule_line,
    terminal.key_line, terminal.STATES, terminal.state_text,
    terminal.state_colour and terminal.format_age; see docs/cli-design.md.

    `drawn` is handed in only while the menu has the keyboard: then the seat named `cursor`
    -- or the first one, when there is no such seat any more -- is highlighted, the page up is
    the one it is on, the screen is written over in place instead of cleared, and `drawn` is
    filled with what a key, a click or the pointer is read against: `order`, the grid's meters,
    ("usage", subscription) each, then the seats' names in order, with the checkout of a project
    naming its feature switches where its heading is; `cursor`, the one highlighted; `spots`,
    the meter, seat or heading on each screen row and the key line's items (`terminal.under`),
    the one under the pointer lit; `seats`, each seat's `(checkout, name)` in screen order
    (`listed_seats`); `leaving`, the screen rows that fade out with each seat (`fade_out`),
    including its details and, for a project's only seat, its heading and the blank before it.
    A seat's state word and any other project's heading only explain (`terminal.Spot`),
    and nothing says what any of them is on the key line; the meter the pointer or the
    highlight is on is lit over its whole cell (`usage_lines`), Enter or a click anywhere on it
    opening its row on `Subscriptions` (`config_subscriptions`), and the two lines at the top
    say the rest of it (`meter_lines`).  The highlighted seat's models and unsent text show
    only while the owner points at it (`pointing`: the pointer on it, or ↑/↓ moved there since
    the pointer last was).  They close once the pointer is on no row (`terminal.away`) or the
    row moves from under it (`terminal.pointer`), and stay closed
    until the pointer or ↑/↓ moves onto a row (`drawn["pointing"]`).  Its options (`seat_options`)
    show as long in its model's place (`seat_cells`): `option` is the one ← and → have lit,
    `drawn["option"]` the one lit as drawn, and `drawn["offers"]` the row that has them, if any.

    `p past` is on the key line while a seat the owner stopped is
    offered (`closed` on its row, `orch.ghost`), the past screen's.  `ask` is the seat `stop` is
    asking about and the card it
    asks on (`terminal.confirm`), `keys` its key line: the card is drawn under its row, the rows
    below moving down or off the page, and `drawn["ask"]` is the screen row of its first line.

    `look` is whether the seats are looked at for this draw or drawn as recorded, and
    `records` the run records it is drawn from, read here when they are not handed in;
    `groups`, `v5o_groups`' answer already in hand, is drawn as it is, and nothing is read.

    `clock`, the menu's `motion.Clock`, is handed each working seat's `●` to breathe while the
    menu has the keyboard, and the news since the draw before: a `!` that turned `needs you`
    pulses, a `✓` that turned `done` settles and a usage bar that moved glides, and a seat `n`
    makes (`born`), those that arrived alone (`came`, `loop`) and the card `ask` draws (`asked`)
    come up as a page's rows do.  Their first frame goes out in the draw's own write, at the
    clock's phase, so nothing jumps when the screen is drawn over.  While a page's content fades
    in, the whole screen is handed to it, to come up out of the background
    (`motion.Clock.rise`).  `fetched` says since when what the screen shows is being fetched --
    the runs a card counts -- or None: the rule under the header glides (`motion.fetching`), from
    that first frame too.

    `doing` is a job the menu waits on with no key read: the screen is written at rest, its
    header naming it (`terminal.doing`), and `drawn["titled"]` says whether it has a header of
    its own to name a job in.
    """
    owned = drawn is not None
    if (not owned and sys.stdout.isatty() and os.environ.get("TERM", "dumb") != "dumb"
            and "NO_COLOR" not in os.environ):
        print("\033[2J\033[H", end="")
    width, height = terminal.width(), terminal.height()
    layout = terminal.layout_width(width)
    ordered, infos, total_needing, _silent = (v5o_groups(cfg, found, records, look=look)
                                              if groups is None else groups)
    words = {info["name"]: info["word"] for info in infos}
    # The heading of a project naming its feature switches is a row as well, its checkout the name.
    order = [name for project in ordered for name in
             ([project["checkout"]] if "switches" in project else [])
             + [info["name"] for info in project["seats"]]]
    if ask:       # the page is laid out by the keys it had, and the question's drawn in their place
        ask_keys, keys = keys, terminal.keys(KEYS, enter="open")
    if past_offered(found):
        keys = keys.replace("c config", "p past   c config", 1)
    # one reading of the wall clock, cached meters and logins for the whole draw, so the grid
    # the screen is laid out around, its news, the new row's state and every frame of a gliding
    # meter are of those cells, and a click signs in what was drawn amber
    now = time.time()
    providers = staffing._cached_providers()
    rows = grid_rows(cfg, now, providers)
    # The row `n` makes says where its orchestrator has no usage left.  The owner picked on 17 Dec
    # 2026: "A new session opens on your marked orchestrator even when it is used up, with a
    # warning … and you switch if you want to."
    fresh = next((info for info in infos if "born" in info), None)
    newrow = fresh and fresh["born"]
    if newrow:
        fresh["count"] = "out of usage" if none_left(cfg, newrow, providers, now) else "new"
    # Seat columns are sized once per draw from every row on screen, so the
    # sentence column starts at the same column under every project.
    widths = v5o_column_widths([seat for project in ordered
                                for seat in project["seats"]], width)
    said_room = max(1, widths["room"] - widths["names"])
    indent = " " * widths["names"]     # under the name
    # why Enter on the new row makes nothing, or made nothing last (`start_born`): amber, its
    # card, on the lines under it as `stop`'s question is, so no row's lines push it off
    warned = newrow and (born_refusal(newrow) or newrow.get("said"))
    refusal = warned if isinstance(warned, orch.RoleRefusal) else None
    asking, card = ask or ((BORN, [indent + terminal.styled(line, "amber") for line in
                                   terminal.wrap(warned, said_room)]) if warned else (None, ()))
    asked = list(card) if asking in words else []
    ending = login_notes(rows, now)
    cells = usage_cells(cfg, now, rows=rows)
    meters_full = usage_lines(cfg, layout, rows=rows, ending=ending, cells=cells)
    # Height is budgeted the way width is: the frame, the usage and the keys always, and the
    # rows in what is left, a page at a time. Sized from the rows on screen, leaving one
    # line for the prompt and one to spare, exactly as the tests check.
    key_text = keys
    # With the keyboard ← and → turn the pages; in a pipe `j` and `k` do.  Either way the key
    # line starts with where the owner is (`page_mark`). Allow two digits to choose the
    # usage layout, then check the actual page count when packing the rows.
    paged_keys = key_text + ("" if owned else "   " + PAGE_KEYS)
    k_single = len(terminal.key_line(key_text, width))
    # the new row's keys turn no pages (`born_key`), so its key line has no page mark
    k_paged = k_single if newrow else len(terminal.key_line(
        paged_keys, width, page_mark(98, 99, owned)))

    def _flat(blocks):
        flat = []
        for block in blocks:
            flat.extend(block)
            flat.append(("", None))  # one blank line between projects
        if flat:
            flat.pop()
        return flat

    # A seat out of usage opens what any row opens and offers nothing: ak takes it on when its
    # usage is back.  The owner, 12 Nov 2026, of `Wait for` and `Go on now with` under it: "I
    # dont like either. I want both to be removed", "the same view as needs you and done".
    said = {info["name"]: detail(info, said_room) for info in infos}
    piped = None if owned else {
        info["name"]: said[info["name"]] + ([who] if (who := crew(info, room=said_room)) else [])
        for info in infos}

    def _seat_blocks(most=None):
        # Every line travels with the name of the seat it draws, or None, so the highlight and a
        # click find a seat on whichever page it lands.
        return [[[(line, info["name"]) for line in block] for info, block in
                 zip(project["seats"], v5o_seat_blocks(project["seats"], width, widths, most,
                                                       piped))]
                for project in ordered]

    def lights(name):
        return owned and name is not None and name == cursor and not terminal.away()

    def heading(project):
        # one naming no switches is no row, yet it explains the project it heads
        name = (project["checkout"] if "switches" in project
                else ("project", project["name"]) if project["checkout"] else None)
        return v5o_header(project, width, lights(name)), name
    headings = [heading(project) for project in ordered]
    seat_blocks = _seat_blocks()
    blocks = [[head] + [pair for block in own for pair in block]
              for head, own in zip(headings, seat_blocks)]
    flat = _flat(blocks) or [("  no sessions; n starts one", None)]     # a row, budgeted as one

    # Each page reserves the most lines any seat on it can show, up to half the screen.
    # Moving the highlight never changes which rows fit (`project_pages`).
    opens = (min(max(map(len, said.values()), default=0), max(1, height // 2))
             if owned else 0)
    # a worker login that ends soon, or has, stands under the usage on every screen, grid or
    # folded, keyboard or not; a compact screen gives it a row
    from . import watch    # here, not at the top: the menu draws without the tick
    token = watch.token_standing()
    standing = ("  " + terminal.styled(terminal.cut(token, layout - 2),
                                       "amber" if "expired" in token else "dim")
                if token else "")
    notice = ["  " + terminal.styled(line, "muted")
              for line in terminal.wrap(release_notice(cfg), layout - 2, spaced=True)]

    def _room(meters, paged, compact=False, opened=None):
        keys = (k_paged if paged else k_single) + (opens if opened is None else opened) + len(notice)
        if compact:
            return height - 2 - (keys + len(meters) + bool(standing))
        under = bool(meters or standing)      # neither: no line for them, nor the blank after it
        above = 3 + bool(notice) if owned else bool(under or notice)
        chrome = 2 + len(meters) + under + above + 1 + keys
        return height - 2 - chrome

    # The usage stays on top and the keys at the bottom, whatever the number of seats: those
    # that do not fit between them turn pages.  Its form is the screen's size alone, so it
    # keeps it while seats come, go and open (the owner, 29 Oct 2026): the whole block wherever
    # that leaves a page `least` rows and OPENS lines for what one of them opens, else its
    # readings, each whole (`usage_summary`); a screen too short for those drops the frame and
    # the blank lines too (compact), and only one with no room for a seat under its heading
    # even then cuts the readings.
    least = LEAST * (2 if width < 104 else 1)     # a row may be two lines (v5o_column_widths)
    summary = usage_summary(cfg, layout, rows=rows, cells=cells)
    block = meters_full or summary     # a width with no grid says the readings
    # the blank under a release's news is one of OPENS; a pipe has no lines at the top, and keeps
    # the room of those two as well
    kept = OPENS - bool(notice) if owned else OPENS + 2
    meters, compact = next((meters, compact) for meters, compact
                           in ((block, False), (summary, False), (summary, True))
                           if compact or _room(meters, True, compact, kept) >= least)
    # the grid's meters are rows the keys reach too, over the seats
    reach = ([("usage", subscription(row)) for row in rows]
             if meters and meters is meters_full else [])
    if cursor not in order and cursor not in reach:
        cursor, option = next((name for name in order if isinstance(name, str)),
                              order[0] if order else None), None    # a seat before any heading
    order = reach + order
    # a seat under its heading: its row and, where it has one, a line under it
    longest = max((len(block) for own in seat_blocks for block in own), default=0)
    need = 1 + min(2, longest)
    up = page       # the page that was up, whatever a layout given up on made of it
    while True:
        if compact:
            # the readings a turning page leaves a seat under its heading, with a line under it, by
            # the screen's size too; else what leaves one row
            spare = _room(meters, True, True, 0) - 3
            if spare < 0 and len(meters) > 1:
                meters = usage_summary(cfg, layout, max(1, len(meters) + spare), rows, cells=cells)
            meters = meters[:max(0, len(meters) + _room(meters, True, True, 0) - 1)]
        paged = len(flat) > 1 and len(flat) > _room(meters, False, compact)     # one page first
        room = _room(meters, paged, compact)
        # the opened lines take only what a page of `least` rows leaves -- on a compact screen what
        # a seat under its heading does -- and a page that fits once they have is one
        opens = max(0, opens - max(0, (need if compact or not paged else least) - room))
        paged = paged and len(flat) > _room(meters, False, compact)
        room = max(1, _room(meters, paged, compact))
        trimmed = seat_blocks if longest <= max(1, room - 1) else _seat_blocks(room - 1)
        pages = (project_pages(list(zip(headings, trimmed)), room + opens,
                               opens={name: min(len(lines), opens) for name, lines in said.items()})
                 if paged else [flat])
        if owned and cursor is not None:
            on = [number for number, lines in enumerate(pages)
                  if any(name == cursor for _, name in lines)]
            # a heading is over every page its project's seats go on to: the one up stays up
            page = up if up in on and isinstance(cursor, Path) else next(iter(on), up)
        page = min(max(page, 0), len(pages) - 1)
        key_lines = terminal.key_line(key_text, width)
        if len(pages) > 1 and not newrow:   # the new row's turn no page
            needing = [any(words.get(name) == "needs you" for _, name in lines) for lines in pages]
            key_lines = terminal.key_line(paged_keys, width, page_mark(
                page, len(pages), owned, (any(needing[:page]), any(needing[page + 1:])), fixed=owned))
        # A wider page count can wrap the keys onto another line.
        if not owned or len(key_lines) <= k_paged:
            break
        k_paged = len(key_lines)
    if ask:
        key_lines = terminal.key_line(ask_keys, width)
        k_single = k_paged = len(key_lines)
        # the usage folds for a question only where its row and its card have no room without
        lacks = lambda meters, compact: (len(asked) + sum(name == asking for _, name in pages[page])
                                         - _room(meters, paged, compact, 0))
        meters, compact = next(form for form in ((meters, compact), (summary, False), (summary, True))
                               if form[1] or lacks(*form) <= 0)
        if 1 + len(asked) > _room(meters, paged, compact, 0):
            # too short even for its row's name alone: the lines under the usage go and the line
            # to spare is taken, then the usage is cut, its last line after the blank above the keys.
            # Under 12 lines the card stays whole and may be longer than the screen.
            notice, standing = [], ""
            kept = height - 2 - len(key_lines) - len(asked)
            if kept < 1 and height >= 12:
                asked.pop()
                kept = max(0, kept + 1)
            meters = usage_summary(cfg, layout, max(1, kept), rows, cells=cells)[:kept]
    # The layout is min(terminal width, 120); beyond that the margin grows, never the text.
    out = []
    # what may move: (key, the word it shows, its first cell, highlighted)
    moves = []
    explains = {}   # each seat row's state word, a cell that explains it
    if not compact:
        out += [terminal.header_line("updating" if updating is not None else "",
                                     time.strftime("%H:%M"), width),
                terminal.rule_line(width, updating or 0)]
    grid = len(out) + 1 if reach and meters is meters_full else None     # its first row
    out += meters
    if (meters and not compact) or standing:
        out.append(standing)
    out.extend(notice)
    if not compact and (notice or not owned and (meters or standing)):
        out.append("")                 # one blank above the two top lines, or the projects
    strip = len(out) + 1 if owned and not compact else None     # those lines' first screen row
    if strip:
        out += ["", "", ""]            # they and one blank above the projects
    body = pages[page] if ordered else flat
    top, above = len(out), None
    at = max((number for number, (_, name) in enumerate(body, 1) if name == asking), default=0)
    if asked and at:
        # The page stays as it was, what a question has no room above hidden while it asks, and
        # its row moves up only by what the page lacks for it.  A screen too short for all of the
        # new row's warning keeps the lines it has room for, never pushing the row off it.
        lines = _room(meters, paged, compact, 0)
        fits = len(asked) if ask else min(len(asked), max(0, lines - 1))
        if refusal is not None and 0 < fits < len(asked):
            asked = [indent + terminal.styled(line, "amber")
                     for line in terminal.wrap(refusal.fit(said_room, fits), said_room)]
        left = max(1, lines - len(asked[:fits]))
        gone = max(0, at - left)
        if gone and body[gone][1]:      # a row that loses a line keeps the one with its name
            body[gone] = next(pair for pair in body if pair[1] == body[gone][1])
        body = (body[gone:at] + [(line, None) for line in asked[:fits]] + body[at:gone + left])
        at -= gone
    else:
        at = 0
    own_rows = [row for row, (_, name) in enumerate(body, top + 1) if name == cursor]
    seats = {info["name"]: info for info in infos}
    selected = seats.get(cursor)
    newborn = selected is not None and "born" in selected  # open while it is typed
    pointer = terminal.pointer()
    if pointer and not newborn and pointer.row not in own_rows:
        pointing, option = False, None    # a redraw moved the row from under the pointer
    # the meter the pointer, else the highlight, is on
    usage_spots = meter_spots(layout, rows, grid) if grid else {}
    on = None if terminal.away() else terminal.pointer_spot(usage_spots).what or cursor
    pointed = metered(on[1], rows) if on in reach else None
    # the options of the seat the owner points at, in its model's place beside its name; none from
    # a pipe, nor where the window ends before they do
    beside = widths["models"] - 1
    reached = beside + sum(seat_options.rooms(widths["orch"] + 1).values())
    offers = (selected if owned and own_rows and selected and not newborn and reached <= layout
              else None)
    stand = own_rows[0] if offers and (pointing or option) and not terminal.away() else None
    # where on that line the pointer is, None while the keys have the highlight
    col = pointer and (pointer.col if pointer.row == stand else 0)
    options, places, option = seat_options.drawn(
        offers, widths["orch"] + 1, beside + 1, option, col) if stand else ("", {}, None)
    shown_models = selected if strip and (
        stand or newborn and own_rows and not terminal.away()) else None
    if strip:
        out[strip - 1:strip + 1] = crew_lines(shown_models, widths, terminal.width())
    breaths = []    # what breathes while a model works: (cell, character, highlighted)
    bars = {}       # each progress line's screen row and slice of terminal.cell_texts
    for line, name in body:
        lit = lights(name)
        if len(out) + 1 == stand:
            line = placed(seat_cells(offers, widths, options)[0])
        text, word = terminal.ANSI.sub("", line), words.get(name)
        if word == "working":
            for tip in tips(line):
                breaths.append(((len(out) + 1, terminal.cells(text[:tip]) + 1), text[tip], lit))
        # a heading, flush left, has its mark in it already
        out.append(terminal.highlight(line, mark=name != above and not isinstance(name, Path))
                   if lit else line)
        if option and len(out) == stand:
            out[-1] = terminal.selected(out[-1], *places[option])
        above = name
        info = seats.get(name)
        # in its column: a model not known yet, `-`, ends a row's first line of two
        if info and (span := line_at(line)) and span.start == widths["lines"]:
            bars[name] = len(out), span
            if info.get("bar"):       # a line that glides to its new length as its plan moves
                moves.append((("bar", name), info["bar"], (len(out), span), lit))
        if word and terminal.state_text(word) in text:
            first = terminal.cells(text[:text.index(terminal.state_text(word))]) + 1
            moves.append((("word", name), word, (len(out), first), lit))
            explains[len(out)] = [(first, first + terminal.cells(terminal.state_text(word)) - 1,
                                   ("state", word))]
        if len(out) == stand:     # a click anywhere else on it opens the seat, as on every row
            explains[len(out)] = [*((*place, cell) for cell, place in places.items()),
                                  *explains.get(len(out), []), (1, layout, None)]
    if owned:
        # The reserved lines end just above the keys.  Unused lines stay blank and none
        # belong to the clickable rows in `body`.
        space = height - 2 - len(key_lines) - (not compact) - len(out)
        # The text takes all the room this page has, not only what every page keeps (`opens`).
        limit = 0 if asked else max(0, min(max(1, height // 2), space))
        lines = (said.get(cursor, []) if limit > 0 and own_rows and (pointing or newborn)
                 and not terminal.away() else [])
        if len(lines) > limit:
            last = terminal.cut(lines[limit - 1] + ("…" if terminal.utf8() else "."), said_room)
            lines = lines[:limit - 1] + [terminal.styled(last, "needs you")]
        out += [""] * (space - len(lines))
        opened = range(len(out) + 1, len(out) + 1 + len(lines))
        out.extend(indent + line for line in lines)
    if not compact:
        out.append("")
    keys_top = len(out)
    if option:
        key_lines = [seat_options.keys(line, option, offers) for line in key_lines]
    out += key_lines
    if not owned:
        print("\n".join(out))
        return page, (len(pages) if ordered else 1)
    heads = {}      # each row's first line: its others say which of them they are from it
    spots = {top + number: ((None, [(1, layout, name)]) if isinstance(name, tuple)
                            else (name, explains.get(top + number, []),
                                  number - heads.setdefault(name, number)))
             for number, (_, name) in enumerate(body, 1) if name}
    spots.update(usage_spots)
    spots.update(terminal.key_spots(key_lines, keys_top + 1))
    # a project's only seat is right under its heading, after a blank line unless it heads the page
    only = {project["seats"][0]["name"] for project in ordered if len(project["seats"]) == 1}
    leaving = {}
    for number, (_, name) in enumerate(body, 1):
        if name in only and name not in leaving:
            leaving[name] = list(range(top + max(1, number - 2), top + number))
        if name in seats:
            leaving.setdefault(name, []).append(top + number)
    if lines:
        leaving[cursor].extend(opened)
    if shown_models:
        leaving[cursor].extend(n for n in range(strip, strip + 2) if out[n - 1])
    if grid and pointed:
        # the one the pointer or the highlight is on lit, and in the two lines at the top what
        # its cell has no room for
        out[grid - 1:grid - 1 + len(meters)] = usage_lines(cfg, layout, lit=pointed, rows=rows,
                                                           ending=ending, cells=cells)
        out[strip - 1:strip + 1] = meter_lines(cfg, pointed, widths, layout, now, rows, ending)
    out = terminal.lit(out, spots)
    moved, rising = "", False
    if clock is not None:
        clock.clear()
        rising = clock.rise(out)
        # keyed on the highlight alone: a line opening for a row already highlighted, as a
        # seat turns done, is news of that seat and stays still
        moves += [(("opened",), ("seat", cursor), None, False),
                  (("page",), page, None, False)]
        if newborn:       # the row `n` makes: its news touched as it is made
            moves.append((("born",), True, None, False))
        # each seat that arrived alone: its news touched as it lands (`loop`)
        moves += [(("came", name), True, None, False) for name in came]
        if at:            # the card `stop` asks on: its news touched as it is asked (`asking`)
            moves.append((("asked",), True, None, False))
        # each meter's (left, said), by its subscription, and the whole grid's cells, while drawn
        # as a grid (None without one, so a draw with no grid at this width changes at once)
        prev = clock.seen and clock.seen.get(("usage",), (None,))[0]
        readings = [(("usage", subscription(row)), cell[2:] if grid else None)
                    for row, cell in zip(rows, cells)]
        news = clock.look({key: shown for key, shown, _, _ in moves} | dict(readings)
                          | {("usage",): tuple(cells) if grid else None})

        def line(name, moving, counted=None):
            row, span = bars[name]
            grow_line(clock, row, out[row - 1], span, moving, counted)
        # As it opens each seat's line grows to its length, row after row, and each meter in the
        # grid with a share left fills from empty beside them, on through the draws until they
        # have -- the read that lands as it opens draws the screen again at once -- each from its
        # own start, until news moves it instead.
        moment = motion.moment()
        if clock.grows is None:
            clock.grows = {name: moment + n * motion.STAGGER for n, name in enumerate(bars)}
            if grid and motion.movable():
                clock.grows.update({key: moment for key, shown in readings if shown and shown[0]})
        for name, began in list(clock.grows.items()):
            if isinstance(name, str):
                if began + motion.GROW <= moment:
                    clock.grows.pop(name, None)
                elif name in bars:
                    line(name, lambda cells: motion.growing(cells, began), (0, began, motion.GROW))
        # Older effects must not overwrite newer news at a shared cell.
        for key, shown, cell, lit in sorted(moves, key=lambda move: news.get(move[0], (0,))[0]):
            since, before = news.get(key, (None, None))
            if shown == "working":
                clock.start([cell], motion.breathing(terminal.state_glyph(shown), shown, lit))
                if key[1] in bars and not seats[key[1]].get("bar"):     # no plan yet
                    line(key[1], motion.circling)
            elif since is None:
                continue
            elif key[0] == "bar" and before:    # the plan moved: its line glides there
                clock.grows.pop(key[1], None)
                if words.get(key[1]) == "done" and news.get(("word", key[1]), (0,))[0] >= since:
                    continue    # turned done as it moved: swept, and full once the light has
                ticked = before[1] == shown[1] and before[0] < shown[0]     # its count counts on
                line(key[1], lambda cells: motion.growing(
                    cells, since, motion.GLIDE, round(len(cells) * before[0] / max(1, before[1])),
                    words.get(key[1]) or "working"), ticked and (before[0], since, motion.GLIDE))
            elif key[0] in ("opened", "page", "born", "came", "asked"):    # what comes up
                coming = {"opened": opened, "page": range(top + 1, top + len(body) + 1),
                          "born": [*own_rows, *opened],
                          "came": [row for row, (what, *_) in spots.items()
                                   if key == ("came", what)],
                          "asked": range(top + at + 1, top + at + 1 + len(asked))}
                for row in coming[key[0]]:
                    clock.begin(key, motion.fading(out[row - 1]), row, since, None)
            elif shown in ("needs you", "done"):
                # its row glows in its word's colour and fades, and a line just done is crossed
                # by one light
                row = cell[0]
                motion.glowing(out[row - 1], shown, motion.NEWS)(clock, row, since, None)
                clock.start([cell], *(motion.pulsing if shown == "needs you" else motion.settling)(
                    terminal.state_glyph(shown), shown, since, lit))
                if shown == "done" and key[1] in bars:
                    clock.grows.pop(key[1], None)
                    line(key[1], lambda cells: motion.sweeping(cells, since))
        # Each gliding meter is news of `clock.look` alone, and each growing meter an entry of
        # `clock.grows`, ended by the first news for its subscription: a reading landing mid-grow
        # or mid-glide glides from the reading before, a draw at a new width before a resize is
        # noticed glides on where both draws have a grid there, arrows leave it moving, and
        # `Clock.settle`/`Clock.forget` end it; where motion is off nothing moves (`clock.start`).
        # A meter this draw shows at once is settled in `seen` so a later draw never revives a
        # change it already jumped to.
        moment = motion.moment()
        glides = {}
        if grid and motion.movable():
            could_glide = bool(prev and usage_lines(
                cfg, layout, rows=[], ending=[(None, None, None)] * len(prev), cells=prev))
            for n, (key, shown) in enumerate(readings):
                if key in news:
                    since, before = news[key]
                    if could_glide and gliding(shown, before) and since + motion.GLIDE > moment:
                        at_now = meter_at(shown[0], since, before, moment)
                        probe = [*cells[:n], (*cells[n][:2], *at_now), *cells[n + 1:]]
                        if usage_lines(cfg, layout, rows=rows, ending=ending, cells=probe):
                            glides[n] = since, before, motion.GLIDE
                elif (began := clock.grows.get(key)) is not None:
                    if shown and shown[0] and began + motion.GROW > moment:
                        glides[n] = began, (0, "0% left"), motion.GROW
        for n, (key, shown) in enumerate(readings):
            if key in news or n not in glides:
                clock.grows.pop(key, None)
            if n not in glides and key in news:
                clock.seen[key] = (shown, None, None)
        if glides:
            until = max(since + took for since, _, took in glides.values())

            def grid_at(when):
                if when >= until:
                    return [terminal.cleared(text)
                            for text in out[grid - 1:grid - 1 + len(meters)]]
                shown = [(*cell[:2], *meter_at(cell[2], *glides[n][:2], when, glides[n][2]))
                         if n in glides else cell for n, cell in enumerate(cells)]
                return [terminal.cleared(text) for text in usage_lines(
                    cfg, layout, lit=pointed, rows=rows, ending=ending, cells=shown)]

            for n in range(len(meters)):
                clock.start([(grid + n, 1)], lambda when, n=n: grid_at(when)[n], until)
        for cell, char, bright in breaths:
            breathe, growing = motion.breathing(char, "working", bright), clock.cells.get(cell)
            if growing:       # a tip still growing in breathes once it is there
                breathe = (lambda now, grow=growing[0], until=growing[1], breathe=breathe:
                           grow(now) if now < until else breathe(now))
            clock.start([cell], breathe)
        if fetched is not None and not compact:     # a compact screen has no rule
            motion.fetching(clock, fetched)
        moved = clock.frame()
    if doing:
        terminal.doing(doing, not compact)
    else:
        terminal.written(out, moved, rising, screen=page)     # another page is another screen
    # each page's first seat or heading drawn on no page before it, so the highlight resting
    # there has that page up: a heading over its project's next page, or a tall seat's rest, is not
    turns, before = [], set()
    for number, lines in enumerate(pages):
        turns.append(next((name for _, name in lines
                           if isinstance(name, (str, Path)) and name not in before), None))
        if number == page and isinstance(cursor, Path) and cursor in before:
            # from that heading, pointed at, ↑ and ↓ go on where it is: over the next seat, which
            # a short screen has on the page after; None is its row on its first page, which a
            # swipe counts and can land on
            below = next(name for rest in pages[page:] for _, name in rest
                         if name in order and name not in before)
            order[order.index(cursor)] = None
            order.insert(order.index(below), cursor)
        before.update(name for _, name in lines)
    drawn.update(order=order, cursor=cursor, pointing=pointing,
                 ask=top + at + 1 if at else None, spots=spots, turns=turns, titled=not compact,
                 seats=listed_seats(ordered), leaving=leaving, option=option, offers=offers)
    return page, (len(pages) if ordered else 1)


def would_stop(name):
    """A dry run's `stop`: the runs stopping that seat would stop (`transitions.seat_runs`)."""
    for run_dir in transitions.seat_runs(name):
        print(f"would stop {run_dir.name}")


def stop_means(runs):
    """What `Stop` means on the card under a seat: `runs`, how many runs stop with the seat, or
    None while they are counted, and what becomes of the seat: `orch.cmd_stop` keeps its record,
    so the past screen reopens it (`show_past`)."""
    stop = ("Its runs stop" if runs is None else "No runs stop" if not runs
            else "1 run stops" if runs == 1 else f"{runs} runs stop")
    return f"{stop} with it; the session moves to past sessions, p, where it reopens where it stopped."


def close_seat(name, dry_run, refused=None, forget=False):
    """End that seat and everything it runs, asking nothing: `close` on a done seat, or
    `Stop`, in a process of their own (`teardown`); on a stopped seat, `x` on the past screen,
    take it off the list (`forget`).

    `orch.cmd_stop` ends the tmux session and then its runs, takes their checkouts and keeps
    the seat -- or, stopped already, takes it only to `forget`.  A refusal goes to `refused`, a
    notice waiting for its Enter unless it says otherwise.
    """
    if dry_run:
        would_stop(name)
        print(f"would stop {name}")
        return
    try:
        orch.cmd_stop([name], forget=forget)
    except config.Error as exc:
        (refused or pause)(f"stop: {exc}")


def stop_behind(name, dry_run):
    """Stop a seat behind the menu, in a process of its own (`teardown`), so the menu's end
    ends nothing halfway.  An adapter manifest its environment (`config.owner_env`) cannot
    read is the stop's refusal, as a process that cannot start is.  A fork of the warm server,
    its imports done, stops it instead where one is ready within HUB_WAIT (`warm.stop_seat`),
    never a dry run's."""
    if not dry_run and warm.stop_seat(name, False, wait=_hub_wait()):
        return
    try:
        subprocess.Popen(teardown(name, dry_run), cwd=config.REPO,
                         env=owner.unmarked(config.owner_env()),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except (config.Error, OSError) as exc:
        pause(f"stop: {exc}")


def teardown(name, dry_run, forget=False):
    """The process `stop` stops a seat in (`stop_behind`, and the past screen's `x`
    removes a stopped one in), marked as its own: `close_seat`, leaving a refusal as a job's
    notice (`orch.job_notices`), since the menu it came from has gone on by then."""
    return [sys.executable, "-c", "import sys; from agentkit import menu, orch, owner; "
            "owner.mark('seat stop'); "
            "menu.close_seat(sys.argv[1], sys.argv[2] == '1', refused=orch.leave_notice, "
            "forget=sys.argv[3] == '1')",
            name, "1" if dry_run else "0", "1" if forget else "0"]


def open_session(cfg, session, dry_run, keyboard=None, starting=None, entered=None):
    """A number: into that seat, or back into the conversation it left behind.

    A seat whose orchestrator has exited, and one tmux no longer holds at all, are both opened
    by resuming their owned conversation or clearly starting fresh -- the same key either way.
    `keyboard`, the one a screen holds the terminal by, is given to the seat at once; but while
    a harness is put back in it, not in a dry run, `starting()` puts that screen up again naming
    the job (`terminal.doing`), and the terminal is given once the harness is back
    (`orch.resume`'s `give`), or before a refusal is said.
    """
    name = session["name"]
    closed = any(session.get(key) for key in orch.CLOSED)
    give = keyboard.give if keyboard else lambda: None
    if starting and closed and not dry_run and terminal.taken():
        starting()
    else:
        give()
    if not closed:
        if dry_run:
            print(f"would attach {name}")
            return
        orch.attach(name, wait=True, session=session, entered=entered)
        return
    if dry_run:
        print(f"would resume {name}")
        return
    try:
        # what it says while the screen is held would be written over it
        orch.resume(cfg, name, wait=True, give=give,
                    log=lambda line: None if terminal.taken() else print(line))
    except config.Error as exc:
        give()
        pause(f"resume: {exc}")


def new_session(cfg, dry_run, keyboard=None, found=None):
    """`n` with no menu drawn: the name, then the orchestrator, a question at a time
    (`orch.select`); Esc goes back, nothing created. Enter at the name leaves it for the
    orchestrator to choose, and a dry run only says what it would start: it creates no
    session, so neither its record nor its harness's rulebook. The terminal is given back once
    all is chosen, for the seat to open on.  `found` is the menu's last listing, so the name is
    asked without another."""
    terminal.frame("new session")
    if not cfg:
        return None               # no configuration means no models to offer
    cfg = config.load()           # the last creation's [defaults], whichever process made it
    taken = orch.taken_names(found)
    name = orch.ask_name(taken, auto=True, screen="new session")
    if name is orch.BACK:
        return None
    unnamed = name is None
    try:
        if keyboard is not None:    # the menu's own, given back below for the seat to open on
            providers = waited(lambda: usage.collect(cfg), "new session", keyboard=keyboard)
        else:
            with closing(terminal.Keyboard()) as own:     # Esc read while the usage is asked
                providers = waited(lambda: usage.collect(cfg), "new session", keyboard=own)
    except Back:
        return None
    selected = orch.select(cfg, providers, prompting=True)
    if selected is orch.BACK:
        return None
    if keyboard is not None:
        keyboard.give()
    if unnamed:
        taken = orch.taken_names()        # its name is chosen now: the questions may have waited
        name = orch.character_name(taken)
    if dry_run:
        orch.refuse_name(name, taken)         # a preview refuses what `orch.create` would
        orch.refuse_start(cfg, selected[0], providers, True)
        reviewers = cfg["defaults"].get("reviewers")
        print(f"would start {name}: {selected[0]}, workers {' '.join(selected[2])}"
              + (f", reviewers {' '.join(reviewers)}" if reviewers is not None else ""))
    elif orch.create(cfg, name, orch.seat_cwd(), prompting=True,
                     selection=(providers, selected), unnamed=unnamed, taken=taken) is None:
        return None
    open_session(cfg, {"name": name}, dry_run)
    return name


def born(found):
    """What `n` makes on a terminal, wherever the highlight is: a seat born last under `UNFILED`,
    which its runs or its orchestrator file it under once it knows the job
    (`orch.file_projectless`, `ak orch project`), with `[defaults]`'s marked executors and
    reviewers as they are, named as typed (`born_key`), else the free character's name
    it opens with (`orch.character_name`) until its orchestrator names it.  Off the listing in
    hand and the usage cache, so the row is up on the next frame; Back where Esc ends a slow
    read."""
    cfg = config.load()           # the last creation's [defaults], whichever process made it
    providers = waited(lambda: usage.collect(cfg), "new session", doing=LEFT)
    default, reason = orch.choose(cfg, providers)
    # Creating the seat saves these marks back to [defaults]. Enter uses only the readings,
    # so a barred reviewer and one with a missing program can pass here. The run checks
    # installation at launch and staffing.pair_refusal explains why neither can review.
    defaults = cfg["defaults"]
    selected = {"orchestrator": default, "workers": list(defaults["workers"]),
                "reviewers": list(role_choices.reviewers(defaults)),
                **orch.drawn_effort(cfg, default)}
    role_choices.inherit(cfg, selected, ())     # with the efforts ticked for them
    taken = orch.taken_names(found)
    return {"cfg": cfg, "typed": "", "taken": taken,
            "name": orch.character_name(taken), "providers": providers, "selected": selected,
            "default": default, "reason": reason}


def born_groups(groups, born):
    """`groups` with the born seat's row last under `UNFILED` -- a heading of its own, after
    every project, where none is on the screen -- and every row numbered down the screen again,
    as the seat will be once it is made (`orch.numbered`)."""
    ordered, infos, *rest = groups
    selected = born["selected"]
    cfg = born["cfg"]
    shown = config.model_at(cfg, selected, selected["orchestrator"], "orchestrator")
    row = {"number": "", "name": BORN, "born": born, "orchestrator": shown, "worker": shown,
           "model": config.model_name(cfg, selected["orchestrator"]),
           "count": "new", "word": "new", "crew": seat_crew(cfg, selected), "tasks": [],
           "repo": None}
    ordered = [{**project, "seats": list(project["seats"])} for project in ordered]
    home = next((project for project in ordered if project["checkout"] is None), None)
    if home is None:
        home = {"name": UNFILED, "seats": [], "checkout": None, "needing": 0, "has_needs": False,
                "word": "idle"}
        ordered.append(home)
    home["seats"].append(row)
    shown = []
    for project in ordered:
        project["seats"] = [{**info, "number": str(len(shown) + n)}
                            for n, info in enumerate(project["seats"], 1)]
        shown += project["seats"]
    return (ordered, shown, *rest)


def born_cells(born):
    """How wide the born row's name is: what is typed and the caret, or its name before a key."""
    return 1 + terminal.cells(born["typed"] or born["name"])


def born_name(born, width):
    """The born row's name cell in `width` cells: what is typed so far in bold -- its end, as a
    field shows it, where it runs past -- then the caret, and before a key, dim, the name Enter
    alone gives it."""
    caret = "▏" if terminal.utf8() else "_"
    typed = born["typed"][-(width - 1):] if width > 1 else ""
    hint = "" if born["typed"] else terminal.cut(born["name"], max(0, width - 1))
    text = (terminal.styled(typed, "bold") + terminal.styled(caret, "accent")
            + terminal.styled(hint, "dim"))
    return text + " " * max(0, width - terminal.cells(typed) - 1 - terminal.cells(hint))


def born_refusal(born):
    """Why Enter makes nothing on the born row: a seat or a rename has the name typed, or its
    crew has no pair that can run (`orch.role_refusal`); else ""."""
    name = orch.session_name(born["typed"]) if born["typed"] else ""
    if name in born["taken"]:
        return f"a seat is called {name} already"
    return orch.role_refusal(born["cfg"], born["selected"], born["providers"])


def born_key(born, key, drawn):
    """One key on the born row: "start", "back" and "models" for Enter, Esc and Tab or a click
    on their keys, "gone" for a keyboard that is gone, else None, having typed a name's
    character -- a space as `-`, as `orch.session_name` would -- or taken the last one back."""
    if key.name == "click":
        item = terminal.under(key, drawn["spots"]).cell
        key = terminal.Key({"⏎": "enter", "enter": "enter", "esc": "esc", "tab": "tab"}
                           .get(item, "other"))
    if key.name in ("enter", "esc", "tab", "eof"):
        return {"enter": "start", "esc": "back", "tab": "models", "eof": "gone"}[key.name]
    if key.name == "backspace":
        born["typed"] = born["typed"][:-1]
    elif key.name in ("char", "space") and len(born["typed"]) < orch.NAME_CAP:
        char = "-" if key.name == "space" else key.char.lower()
        if re.fullmatch(r"[a-z0-9_-]", char):
            born["typed"] += char
    return None


def born_models(born, keyboard):
    """Tab on the born row: its models and efforts on `c`'s screen (config_matrix), changed on
    the row alone; true where Enter there starts the seat, false where Esc brings them to the
    row."""
    return config_matrix(born["cfg"], keyboard, selected=born["selected"],
                         providers=born["providers"], born=True)


def start_born(born, dry_run, keyboard):
    """Make the born seat and open it, filed under its project: by the name typed, else the
    one the row showed, which its orchestrator replaces (`unnamed`); a dry run only says what it
    would start.  The name, None where nothing was made, or _CANCELLED where a bare Esc stopped
    its login.  The names taken are read
    again: another menu may have made a seat since the row opened, and `create` would write
    over its record, so a name taken since is another free character's.  Refused first as
    `orch.create` would refuse it, so no login runs for a seat that cannot start; then, where
    the orchestrator's harness says it has no login for the account the seat opens on
    (`seat_auth` False), that harness's `login` runs on this terminal, as `config · add a
    subscription` runs one (_adapter_verbs): one that does not finish makes nothing, and says
    so under the row (`said`).  `keyboard` gives the terminal back once the seat is made, for
    it to open on, or where its harness takes this terminal itself (`orch.create`)."""
    born["said"] = ""
    taken = orch.taken_names()
    unnamed = not born["typed"]
    name = (orch.session_name(born["typed"]) if not unnamed else born["name"]
            if born["name"] not in taken else orch.character_name(taken))
    cfg, selected = born["cfg"], born["selected"]
    model = selected["orchestrator"]
    orch.refuse_name(name, taken)
    account = orch.refuse_start(cfg, model, born.get("providers") or {}, True)
    if dry_run:
        print(f"would start {name}: {model}, workers "
              f"{' '.join(selected['workers'])}, reviewers {' '.join(selected['reviewers'])}")
    else:
        entry = config.model(cfg, model)
        harness, provider = entry["harness"], entry["provider"]
        if (harness_plugin(harness).seat_auth(account, provider)[0] is False
                and (failed := _adapter_verbs(
                    keyboard, harness, ("login",), model, account, provider, cfg=cfg,
                    unfinished=f"{config.harness_name(harness)} login did not finish; "
                               "no session was started"))):
            if failed is _CANCELLED:
                return failed
            born["said"] = failed
            return None
        # a new seat takes [defaults]' ticks (config.new_session): the row's, as its page left them
        ticked = {**cfg["defaults"], role_choices.FIELD: {}, **selected}
        if orch.create({**cfg, "defaults": ticked}, name, orch.seat_cwd(), prompting=True,
                       selection=(born["providers"], (model, born["reason"]
                                  if model == born["default"] else "selected",
                                  selected["workers"], selected["reviewers"],
                                  selected.get("efforts") or {})),
                       unnamed=unnamed, taken=taken, give=keyboard.give) is None:
            return None
    keyboard.give()
    open_session(cfg, {"name": name}, dry_run)
    return name


def smoke_run(state, resolved=None):
    """The suite's task or repo lives in its sandbox; a run's title proves nothing.  A pass over
    every run hands each call the same `resolved`, so a path many runs name, and the sandbox
    itself, are resolved once; in strings, since pathlib's own was most of a read of a few
    thousand runs."""
    resolved = {} if resolved is None else resolved
    if None not in resolved:          # the sandbox, under the one key no path is
        resolved[None] = os.path.join(os.path.realpath(config.TMP), "")
    for key in ("task", "repo"):
        value = state.get(key)
        if not isinstance(value, str) or not value:
            continue
        if value not in resolved:
            try:
                path = os.path.expanduser(value)
                real = os.path.realpath(path)
            except (OSError, ValueError):
                real = ""
            resolved[value] = (real.startswith(resolved[None])
                               and real[len(resolved[None]):].startswith("smoke-")
                               and not looped(path) and not looped(real))
        if resolved[value]:
            return True
    return False


def looped(path):
    """Whether stat finds a loop: `realpath` can erase `loop/..` or cross a missing `gone/..`,
    so `smoke_run` checks both spellings before calling a run the suite's."""
    try:
        os.stat(path)
    except OSError as error:
        return error.errno == errno.ELOOP
    return False


class _RunRecords:
    """The census a starting screen reads in place of every run.json: what `parsed` keeps of
    each run's record, a row per run under the stat it keeps it by."""

    table = "records"
    parse = staticmethod(record._state)
    validate = None

    @classmethod
    def current(cls, held, *, cache=True):
        root = config.RUNS, config.STATE, os.getpid(), cache
        if held is not None:
            if held.root == root:
                return held
            held.close()
        return cls(root, cache=cache)

    def __init__(self, root, *, cache=True):
        self.root, self.saved, self.db, self.reader = root, {}, None, open_runs.Reader()
        if not cache:
            return
        # The cache before RUN_RECORDS: nothing reads it, and a run still on that install that
        # writes it again loses it to the next process here.
        for old in ("run-records.jsonl", "run-records.lock", "run-records.tmp"):
            try:
                (config.STATE / old).unlink(missing_ok=True)
            except OSError:
                pass
        try:
            self.db = sqlite3.connect(config.STATE / RUN_RECORDS, timeout=0,
                                      check_same_thread=False)
            self.db.execute(f"CREATE TABLE IF NOT EXISTS {self.table} (name TEXT PRIMARY KEY, value TEXT)")
            for name, stamp, state in self._rows(self.db):
                self.saved[name] = stamp
                parsed.keep(config.RUNS / name / "run.json", self.parse, stamp, state)
        except sqlite3.Error:
            self.close()       # the run files remain authoritative, even with no writable cache

    @classmethod
    def _rows(cls, db, only=None):
        query, args = (" WHERE name = ?", (only,)) if only is not None else ("", ())
        with closing(db.execute(f"SELECT name, value FROM {cls.table}{query}", args)) as rows:
            for name, value in rows:
                try:
                    stamp, state = json.loads(value)
                    if (not isinstance(name, str) or name in ("", ".", "..") or os.sep in name
                            or not isinstance(stamp, list) or len(stamp) != 5
                            or not all(type(n) is int for n in stamp) or not isinstance(state, dict)
                            or cls.validate is not None and not cls.validate(state)):
                        continue
                    yield name, tuple(stamp), state
                except (ValueError, TypeError, RecursionError):
                    continue

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def snapshot(self, runs):
        self.save(directory for directory, _ in runs)
        resolved = {}
        return [(directory, state) for directory, state in runs if attended(state, resolved)]

    def save(self, run_dirs, went=None):
        """Write down what `parsed` keeps of those runs that the census does not hold.  A run gone
        takes its record out of both, since nothing reads its path again for `parsed` to forget
        it: those `went` names, or with None every one the census holds that is not among them."""
        names, changed = set(), []
        for run_dir in run_dirs:
            stamp, state = parsed.kept(os.path.join(run_dir, "run.json"), self.parse) or (None, None)
            if state is None:
                continue
            names.add(run_dir.name)
            if self.saved.get(run_dir.name) != stamp:
                self.saved[run_dir.name] = stamp
                if self.db is not None:
                    changed.append((run_dir.name, json.dumps([stamp, state])))
        removed = self.saved.keys() - names if went is None else went
        for name in removed:
            parsed.forget(config.RUNS / name / "run.json", self.parse)
            self.saved.pop(name, None)
        if self.db is not None and (changed or removed):
            try:
                with self.db:
                    self.db.executemany(f"INSERT INTO {self.table} VALUES (?, ?) ON CONFLICT(name) "
                                        "DO UPDATE SET value = excluded.value", changed)
                    self.db.executemany(f"DELETE FROM {self.table} WHERE name = ?",
                                        ((name,) for name in removed))
            except (sqlite3.Error, UnicodeError):
                pass           # another process can fill the cache; this one keeps its reads


class _SeatRecords(_RunRecords):
    table = "seat_records"
    parse = staticmethod(record.seat_summary)
    validate = staticmethod(record.valid_seat_summary)
    recovered = {}    # directory: (stamp, a seat's own record) as a look proved it, replaced whole by the next

    def recover(self, directory, proof, candidates, error):
        """A failed read's candidate: `proof`, else `parsed`'s or the census's whole row, at its stamp after each."""
        def held():
            yield from filter(None, (proof, parsed.kept(directory / "run.json", record._state)))
            with suppress(sqlite3.Error, UnicodeError), closing(sqlite3.connect(
                    (config.STATE / RUN_RECORDS).as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                yield from ((stamp, state) for _, stamp, state in _RunRecords._rows(db, directory.name))

        for found in held() if error.errno not in record.GONE else ():     # gone: no proof of it stands, whatever stat finds
            if found[1] is not None and (now := _receipt(directory)) in (None, found[0]):
                candidates[directory] = found       # unshown while a stat fails as a disk may
                return found[1] if now else None

    def confirm(self, shown, mine, candidates, seat, damaged):
        """`select`'s (shown, mine), a recovered run `seat`'s once a strict walk after selection then its stamp hold."""
        names = dict.fromkeys(damaged, False)
        def owner(state):     # where its walk ends; None: a read that may pass failed, False: for good
            if (name := transitions.launched_name(state)) not in names:
                try:
                    names[name] = config.followed_session(name)[0]
                except config.Error as error:
                    names[name] = None if isinstance(error.__cause__, OSError) else False
            return names[name]

        held, self.recovered, stale, mine = self.recovered, {}, set(), set(mine)
        for directory, proof in candidates.items():
            at = owner(proof[1]) if (was := held.get(directory) is proof) or directory in mine else None
            if at != seat:
                mine.discard(directory)
            if (now := _receipt(directory)) != proof[0]:
                stale.add(directory)
            if now == proof[0] and directory in mine or was and at is not False and now in (None, proof[0]):
                self.recovered[directory] = proof
        return [(d, s) for d, s in shown if d not in stale], mine


def _receipt(directory):
    """Its run.json's stamp, `parsed._ABSENT` where it is `record.GONE`, None where a stat failed as a disk may."""
    try:
        return parsed._stamp(os.stat(directory / "run.json"))
    except OSError as error:
        return parsed._ABSENT if error.errno in record.GONE else None


def attended(state, resolved=None):
    """Whether a screen counts a run: it is neither unattended nor the suite's own (`smoke_run`)."""
    return not state.get("unattended") and not smoke_run(state, resolved)


def run_records(*, cache=True, rest_may_lag=False, strict=False, seat=None):
    """Every run's record, each every reader's (`record.runs`), so only read.

    A process's first pass hands `parsed` the census saved in SQLite, so it opens only a run.json
    changed since; each pass saves what `parsed` keeps anew.  SQLite commits only changed rows
    and keeps other processes' reads whole.  Cache failures leave the run files authoritative.
    With cache=False, no persistent cache is read or written.  Either way a run gone leaves
    memory at the next pass.

    Unattended runs and tasks or repos resolving under ~/.agentkit/tmp/smoke-* are left out.
    Paths are resolved on every pass that looks at every run: a symlink can move without a run.json
    changing. Bad run files are skipped, never repaired.

    With `rest_may_lag`, the main screen's read all day, only the open runs are looked at and a
    run at rest is as the last full read found it (`open_runs`), on the rows and in what a look
    decides from them; an open run's paths are resolved only once its record changed, so a symlink
    that moved shows by the next full read; the list comes back the same object while nothing
    changed.  Every other caller decides on what it reads, and looks at every run.

    With `strict`, a run that a retry may read raises (`record.runs_now`).

    With `seat`, a tick's card for that seat, only the runs that can decide for it are given
    (`transitions.seat_candidates`), their directory `Path`s built and paths resolved only once
    chosen, as every seat asks in turn; the census is neither read nor written.
    """
    global _RUN_RECORDS
    with parsed.CENSUS_LOCK:
        if seat is None:
            _RUN_RECORDS = _RunRecords.current(_RUN_RECORDS, cache=cache)
            if rest_may_lag:
                return _RUN_RECORDS.reader.read(attended, _RUN_RECORDS.save)
        runs = record.runs_now(strict=True) if strict else (record.runs() if seat is None else record.runs(paths=False))
        if seat is None:
            return _RUN_RECORDS.snapshot(runs)
    resolved = {}
    return [(Path(directory) if isinstance(directory, str) else directory, state)
            for directory, state in transitions.seat_candidates(seat, runs)
            if attended(state, resolved)]


def seat_records(name):
    """Whole runs for one seat and every peer's part in `supersession_index`."""
    if look.passing():
        return run_records()
    paths, seats, damaged = {}, {}, set()

    def owned(state):     # by a walk strict at every hop, else by resolve_session, which keeps historical names
        if (launched := transitions.launched_name(state)) is not None and launched not in seats:
            seats[launched] = None
            for walk in (lambda: config.followed_session(launched)[0], lambda: config.resolve_session(launched)):
                try:
                    seats[launched] = walk()
                    break
                except config.Error as error:      # a chain any walk found damaged keeps no recovered run
                    isinstance(error.__cause__, OSError) or damaged.add(launched)
        return seats.get(launched) == name

    def prefetch(state):
        # Known peers need no whole record. Selection still resolves every peer's paths
        # after the scan, when a rename or a changed symlink can affect replacements.
        if seats.get(transitions.launched_name(state), name) != name:
            return False
        return attended(state, paths) and owned(state)

    def select(runs):
        paths.clear()
        seats.clear()
        shown = _SEAT_RECORDS.snapshot(runs)
        return shown, {d for d, s in shown if owned(s)}

    global _SEAT_RECORDS
    with parsed.CENSUS_LOCK:
        _SEAT_RECORDS = _SeatRecords.current(_SEAT_RECORDS)
        return record.seat_runs(prefetch, select, _SEAT_RECORDS, name, damaged)


def unread(prov, weekly, readable, now):
    """Why a usage row has no reading to draw: the two or three words after the `—`.

    `readable` with no shared week among it is the one case where a number *was* read and
    still cannot be drawn: every week this provider reports is some model's own cap, and a
    private cap is never shown as the provider's.

    `no login` is said here and nowhere else, and only on the harness's own `auth` verb saying
    no: the seat's credentials are absent or expired, and the remedy is to log in.  A probe the
    endpoint refused says nothing anywhere: its reading stands on the row where there is one,
    and where there is none the words below say that instead.
    """
    if readable:
        return "no shared week"
    if prov.get("none") and not prov.get("error"):
        return "no meter"
    if weekly and all(isinstance(m, dict) and usage._past(m, now) for m in weekly):
        return "window reset"
    if weekly:
        return "bad reading"
    if prov.get("logged_in") is False:
        return "no login"
    error = str(prov.get("error") or "")
    for pattern, words in UNREAD:
        if pattern.search(error):
            return words
    if prov.get("meters"):
        return "no weekly meter"
    return "not reached" if error else "no reading yet"


def scoped_notes(cfg, provider, weekly, shared):
    """(named, claimed): notes on these weekly meters that are one model's own cap.

    A cap its provider names (`scope`) is `Fable 100% left`, whatever the shared week reads:
    the owner asked to see what it has left beside when the week resets (10 Nov 2026).  One
    only a model's `meter` in config.toml claims is `Fable 41%`, said only where a shared week
    reads otherwise: the note is there for the gap.
    """
    named, claimed = [], []
    for meter in weekly:
        if meter.get("scope"):
            named.append(f"{meter['scope']} {percent_left(meter)}% left")
            continue
        if shared is None or meter is shared or percent_left(meter) == percent_left(shared):
            continue
        owner = next((name for name, entry in config.model_entries(cfg).items()
                      if entry.get("provider") == provider
                      and entry.get("meter") == meter.get("name")), None)
        if owner:
            claimed.append(f"{owner.capitalize()} {percent_left(meter)}%")
    return named, claimed


def percent_left(meter):
    """What this meter has left, as the row shows it: a whole number of percent."""
    return round(max(0, min(100, 100 - meter["used"])))


def in_hand(prov):
    """`1 reset in hand`, `2 resets in hand`: the usage-limit resets this subscription holds,
    for the owner to spend on `c` (config_spend_reset); "" with none, or none known.  Where its
    reading names their kinds it says them in its order: `1 weekly, 3 Fable resets in hand`."""
    held = int(usage.resets_held(prov, time.time()) or 0)
    kinds = ", ".join(f"{kind['left']:g} {kind['kind']}" for kind in prov.get("reset_kinds") or [])
    said = f"{kinds or held} reset{'' if held == 1 else 's'} in hand" if held > 0 else ""
    # its kinds are the reading's words: drawn as limit_notes draws them, by which it is found
    # among those notes
    return terminal.plain(said)


def resets_note(meter, now):
    """`resets Fri 14:00`, `resets 23 Oct` or `resets in 3d`: `ak usage`'s `resets`, as words."""
    when = usage.reset_when(meter, now)
    return f"resets {when}" if when else ""


def _visible_reading(prov, now):
    """`prov` as `usage.display_reading` sees it, tolerating malformed sibling pace values."""
    try:
        if not isinstance(prov, dict):
            return None
        raw = prov.get("meters")
        if raw is not None and not isinstance(raw, list):
            return None
        # Normalize pace so display_reading never fails on a malformed sibling.
        clean = {**prov, "meters": [
            {**m, "pace": usage._number(m.get("pace"))} if isinstance(m, dict) else m
            for m in (raw or [])]}
        return usage.display_reading(clean, now)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def session_window(prov, now):
    """The 5h window this account reports that a note can be read from, or None.

    The furthest along of its visible session meters with a numeric used% in a window that has
    not rolled over; the week aside, this is what stops a turn first.
    """
    view = _visible_reading(prov, now)
    meters = [m for m in usage.legible(view, now) if m.get("window_secs") == usage.SESSION_SECS]
    return max(meters, key=lambda m: m["used"]) if meters else None


def session_note(prov, now):
    """(rank, note) for what is left of the 5h window, or None when it reports none.

    `5h 40% left` while it has room; once it reads 100% used, when it opens again (`5h
    spent until 14:00`, the local hour).  The spent note ranks first, so it is the note that
    survives where only one can.
    """
    meter = session_window(prov, now)
    if meter is None:
        return None
    if meter["used"] >= 100:
        when = usage.reset_when(meter, now)
        if when and ":" in when:
            return -1, f"5h spent until {when.split()[-1]}"
        if when and when.startswith("in "):
            return -1, f"5h spent {when}"
        if when:
            return -1, f"5h spent until {when}"
        return -1, "5h spent"
    return 2, f"5h {percent_left(meter)}% left"


def fault(prov):
    """`? <reason>`: the adapter's own one line for a probe that failed, or "" when it did not.

    The meter the failed probe read still stands, so the row keeps its bar; the reason is
    beside it because a bare `?` sends the reader to `ak usage` to learn a single sentence.
    A refusal is not a reason: words that only say the probe was refused say nothing here,
    and the reading's age says the rest.
    """
    if usage.refusal_text(prov, prov.get("error")):
        return ""
    reason = " ".join(str(prov.get("error") or "").split()).removeprefix("unknown: ")
    return ("? " + reason).strip() if prov.get("error") else ""


def fitting(notes, room):
    """Which of these notes fit in `room` cells, drawn in the order the row reads them.

    A note too long for the room gives way on its own, and the ones after it are not thrown
    out with it: `as of 14:02` is worth having on a phone even where
    `resets Fri 14:00` will never fit.  Each note carries how much it is worth keeping when
    only some can be -- a spent 5h window first, then when the week is back, then why the
    reading may be wrong, then the 5h window, then a cap config.toml claims -- and they are
    offered in that order and drawn in the row's.
    """
    kept, used = set(), 0
    for index in sorted(range(len(notes)), key=lambda i: notes[i][0]):
        needs = terminal.cells(notes[index][1]) + (3 if kept else 0)
        if used + needs <= room:
            kept.add(index)
            used += needs
    return [note for index, (_, note) in enumerate(notes) if index in kept]


def _note_styled(part):
    """A note in the dim style, with a fault's `?` kept in the attention style it earns."""
    if part.startswith("?"):
        return terminal.styled("?", "attention") + terminal.styled(part[1:], "dim")
    return terminal.styled(part, "dim")


def usage_rows(cfg, providers=None):
    """Each usage row `usage_lines` draws, in its order: the provider, the row's label, the
    reading it is drawn from, out of the cached meters, and its account, None for the
    provider's single row.  A provider whose table says `mode = "free"` is no subscription
    and has no row; the rest run in the order config.toml names them.  `providers` is the cached
    meters already in hand, read here when they are not handed in."""
    providers = staffing._cached_providers() if providers is None else providers
    rows = []
    for name in cfg["providers"]:
        if cfg["providers"][name].get("mode") == "free":
            continue
        for account in config.accounts(cfg, name) or [None]:
            rows.append((name, config.account_label(cfg, name, account),
                         usage.account_reading(providers.get(name), account), account))
    return rows


def grid_rows(cfg, now, providers=None):
    """The rows of `usage_rows` that have a cell on a usage grid at `now` (`reading`)."""
    return [row for row in usage_rows(cfg, providers=providers)
            if reading(cfg, row[0], row[2], now)[5]]


def none_left(cfg, born, providers, now):
    """Whether no login has usage left for the new row's orchestrator, by `providers`, the cached
    meters: each has a plan that is over, a refusal in force (usage.parked_until), or a full meter
    gating it and no credits (usage.spent_meter).  A login that cannot be read is not known to be
    spent.  The logins are those `cfg` lists now, as the grid draws them; the model is the row's
    own (`born["cfg"]`), as Enter starts it, whatever Models runs since."""
    opened, model = born["cfg"], born["selected"]["orchestrator"]
    provider = config.model(opened, model)["provider"]
    logins = config.accounts(cfg if provider in cfg["providers"] else opened, provider)
    try:
        return all(usage.parked_until(opened, model, login, now) is not None or usage.spent_meter(
                       opened, model, {provider: {**login, "meters": usage.legible(login, now)}})
                   or login.get("expired")
                   for login in (usage.account_reading(providers.get(provider), account)
                                 for account in logins or [None]))
    except (AttributeError, KeyError, TypeError, ValueError):     # as `reading` takes a bad one
        return False


def subscription(row):
    """A usage row's subscription (usage_rows): its provider and account, the usual login one
    whether config.toml lists it as `default` or lists no account."""
    return row[0], row[3] or config.DEFAULT_ACCOUNT


def key_harness(whose, runs=None):
    """The harness waiting for this subscription's security key, until recovery releases it."""
    for _, state in run_records(rest_may_lag=True) if runs is None else runs:
        if state.get("state") != "waiting_login" or "login_back_at" in state:
            continue
        wait = state.get("login_wait")
        harness = record.text(state, "waiting_for")
        if (isinstance(wait, dict) and (wait.get("provider"), wait.get("account")) == whose
                and type(wait.get("after")) is int and harness and config.HARNESS.fullmatch(harness)):
            return harness


def metered(mine, rows):
    """The number, from 1, of subscription `mine` on usage rows `rows`, or None."""
    return next((number for number, row in enumerate(rows, 1) if subscription(row) == mine), None)


def restored(handed):
    """The highlight `loop`'s restart hands new code: in JSON, as a seat may be named anything,
    a meter as its subscription.  Code from before handed a bare name, a seat's."""
    try:
        cursor = json.loads(handed)
    except ValueError:
        cursor = handed
    if isinstance(cursor, list):
        return "usage", tuple(cursor)
    cursor = cursor if isinstance(cursor, str) else handed    # a bare `123`, read as a number
    return Path(cursor) if cursor.startswith("/") else cursor


def usage_summary(cfg, width, most=None, rows=None, cells=None):
    """The usage block folded, for a screen too short for it and a few rows under it: each
    subscription's label and what it has left -- `17%`, a spent week's credits where they fit,
    else `0%`, as on its row, `0%` once spent until its reset, `—` with no reading -- whole, as
    many to a line as fit, ` · ` between; in `most` lines, the last ending in ` · …` where
    readings are left out."""
    def fill(found, room):
        lines = [[]]
        for _, label, left, said in found:
            figure = (f"{left}%" if left else said if left == 0 and terminal.cells(said) <= room
                      else "—" if said[0] == "—" else "0%")
            # a label too long for the room gives way, never what it has left
            spare = room - 1 - terminal.cells(figure)
            part = f"{terminal.cut(label, spare)} {figure}" if spare > 0 else figure
            if lines[-1] and terminal.cells(" · ".join(lines[-1] + [part])) > room:
                lines.append([])
            lines[-1].append(part)
        return [line for line in lines if line]
    found = usage_cells(cfg, rows=rows) if cells is None else cells
    lines = fill(found, width - 2)
    if most is not None and len(lines) > most:
        # the last line keeps room for ` · …`, a label giving way to it as to the width
        lines = lines[:most - 1]
        lines.append(fill(found[sum(map(len, lines)):], width - 6)[0] + ["…"])
    return ["  " + " · ".join(line) for line in lines]


def _usable_window(meter):
    """True when `meter` omits `window_secs` or names a positive window length."""
    if "window_secs" not in meter:
        return True
    secs = usage._number(meter["window_secs"])
    return secs is not None and secs > 0


def reading(cfg, name, prov, now):
    """(shared week or None, why it has none (`unread`), readable meters, age, credits, whether
    its last refresh read anything, so it has a cell on a usage grid) of `prov`."""
    try:
        view = _visible_reading(prov, now)
        if view is None:
            return None, "bad reading", [], "", "", False
        raw = prov.get("meters") or []
        readable = usage.readable(view, now)
        credits = usage.credits_note(view)
        # Prefer usable durations for the shared week while keeping other measured windows.
        usable = {**view, "meters": [m for m in view["meters"] if _usable_window(m)]}
        week = usage.shared_week(cfg, name, usable, now) or usage.shared_week(cfg, name, view, now)
        if week is not None:
            return week, False, readable, usage.as_of(view, now), credits, True
        raw_weekly = [m for m in raw
                      if not isinstance(m, dict) or m.get("window_secs") != usage.SESSION_SECS]
        hidden = usage._windows_hidden(view)
        live = [] if hidden else [m for m in raw if not (isinstance(m, dict) and m.get("retained"))]
        weekly = [m for m in live
                  if not isinstance(m, dict) or m.get("window_secs") != usage.SESSION_SECS]
        # A balance counts at 0 too, and a window that has rolled over since, read as of time 0.
        # Once off the cache its trace is a window `retained` beside it or the error noted, that
        # all have reset or the answer's own of a malformed one beside it: an answer with no
        # window is a failed refresh, `hidden`.  Else a cell would go at each reset till the next.
        read = bool(view.get("credits") is not None or not hidden and (
            usage.legible(prov, 0) or unread(prov, [], [], now) in ("window reset", "bad reading")))
        if (not weekly and view.get("logged_in") is not False and raw_weekly
                and all(isinstance(m, dict) and usage._past(m, now) for m in raw_weekly)):
            weekly = raw_weekly
        return (None, unread({**prov, "meters": live}, weekly, readable, now), readable,
                usage.as_of(view, now) if credits else "", credits, read)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None, "bad reading", [], "", "", False


def usage_cells(cfg, now=None, rows=None):
    """Each subscription's (provider, label, left, said), in `usage_rows`' order: `left` 1 to
    100 and `said` its `NN% left`; 0 for a spent week on credits or a balance alone,
    `said` them; or None, `said` its `empty until <when>`, or `—` and why (`unread`).  `rows`
    is `usage_rows`' answer already in hand, read here when it is not handed in."""
    now = time.time() if now is None else now
    found = []
    for name, label, prov, _ in usage_rows(cfg) if rows is None else rows:
        week, why, _, _, credits, _ = reading(cfg, name, prov, now)
        if week is None:
            found.append((name, label, 0, credits) if credits else (name, label, None, f"—  {why}"))
            continue
        left = percent_left(week)
        if left or credits:
            found.append((name, label, left, f"{left}% left" if left else credits))
        else:
            when = resets_note(week, now).removeprefix("resets ")
            found.append((name, label, None, f"empty until {when}" if when else "empty"))
    return found


def meter_at(left, since, before, now, took=motion.GLIDE):
    """(left, said), as `usage_cells` says them, of a meter moving (`gliding`, or growing in as
    ak opens) to `left` from `before` at `now`, eased in `took` seconds from `since`, and `before`
    while that is 0."""
    first = before[0] or 0
    shown = round(first + (left - first) * motion.eased((now - since) / took))
    return (shown, f"{shown}% left") if shown else before


def gliding(shown, before):
    """Whether a meter glides (`meter_at`) to `shown` from `before`, the reading the draw before
    showed, each (left, said) as `usage_cells` says them: where it has a share left now and had
    a reading before, from `empty until …` counting up from 0; one unread (`—`) before, or
    empty or unread now, changes at once."""
    return bool(shown and shown[0] and before and (before[0] or before[1][:1] != "—"))


def meter_moves(rows, cells, lines, drawing):
    """A page's meters as its `moves` (matrix_key), hiding which glide to a new reading, from
    where, till when and what each frame draws: one a meter, ("usage", subscription) its key
    and its reading, of `usage_cells`' `cells` of `rows`, its value.  Meter n is on line
    `lines[n]` of those `drawing(cells)` draws, {line: text}.  The meters gliding in one draw
    are its moves' together, each start animating its line whole till the last of them on it
    ends, then at rest, each frame the page's drawing of the line with every one at its reading
    then -- the line at rest where that draws other lines, or that one wider than the screen --
    so no frame can fail.  A meter shown at once is settled (`Clock.seen`), so no later draw
    that can move, as a short screen grown taller, revives it."""
    rest, glides = drawing(cells), {}

    def frame(line, until, when):
        if when < until:
            drawn = drawing([(*cell[:2], *meter_at(cell[2], *glides[n], when)) if n in glides
                             else cell for n, cell in enumerate(cells)])
            if drawn.keys() == rest.keys() and terminal.cells(drawn[line]) <= terminal.width():
                return terminal.cleared(drawn[line])
        return terminal.cleared(rest[line])

    def move(n, key, value):
        def start(clock, row, since, before):
            if (motion.movable() and gliding(value, before)
                    and since + motion.GLIDE > motion.moment()):
                glides[n] = since, before
            else:
                clock.seen[key] = value, None, None
            ends = [glides[m][0] + motion.GLIDE for m in glides if lines[m] == lines[n]]
            if ends:
                until = max(ends)
                clock.start([(row, 1)], lambda when: frame(lines[n], until, when), until)
        return lines[n], key, value, start
    return [move(n, ("usage", subscription(row)), cell[2:]) for n, (row, cell) in
            enumerate(zip(rows, cells))]


def meter_lit(shown, moved, fresh=False):
    """A move's start (matrix_key): one light crosses the bar of `shown`, a meter's line of
    `Subscriptions` with a bar (`barred`), from `since` (`motion.sweeping`), `moved(began)`
    told when the light begins on each draw it moves.  Where a glide is already running on the
    line (`Clock.cells`) and the light has not begun yet (`fresh` or `since` still ahead), the
    glide plays until its end and the light begins there; once the light is already crossing, it
    stays on each gliding frame's bar until its sweep ends, and the glide finishes after it.  With
    any glide, frames at rest are padded to the drawn row's width before clearing any longer
    glide frame so the pointer's light on the cell stays; with none, the line is as long as at
    rest."""
    def start(clock, row, since, _):
        now = motion.moment()
        if since + motion.SWEEP <= now:
            return
        glide = clock.cells.get((row, 1))
        began = glide[1] if glide and (fresh or now < since) else min(since, now)
        swept = began + motion.SWEEP
        until = max(glide[1], swept) if glide else swept
        screen = terminal.on_screen()
        pad = " " * max(0, (terminal.cells(screen[row - 1]) if 0 < row <= len(screen) else 0)
                        - terminal.cells(shown))

        def lit_bar(text, when):
            clear = text.endswith("\033[K")
            body = text.removesuffix("\033[K")
            plain = terminal.ANSI.sub("", body)
            found = re.search(r"([━╸─]{4,}|[=-]{4,}) +\d+%", plain)     # the bar, before its share
            if not found:
                return text
            written = terminal.cell_texts(body)
            first = len(terminal.cell_texts(plain[:found.start(1)]))
            cells, _ = motion.sweeping(written[first:first + len(found[1])], began)
            out = ("".join(written[:first]) + "".join(cell(when) for cell in cells)
                   + "".join(written[first + len(cells):]))
            return f"{out}\033[K" if clear else out

        def at(when):
            if glide and when < glide[1]:
                frame = glide[0](when)
                return frame if when < began or when >= swept else lit_bar(frame, when)
            lit = shown if when < began or when >= swept else lit_bar(shown, when)
            return terminal.cleared(lit + pad) if glide else lit
        clock.start([(row, 1)], at, until)
        if clock.cells.get((row, 1)) == (at, until):  # not where nothing moves, nor once crossed
            moved(began)
    return start


COLUMN = 33       # cells of a subscription's label, meter and share: the least a cell sharing a line has


def usage_columns(width):
    """How many subscriptions a line of the grid holds at `width`: one to three, two apart."""
    return max(1, min(3, width // (COLUMN + 2)))


def usage_cell(width, n):
    """(first, last), the columns from 1 of the `n`th cell, from 0, of a line of the grid
    `usage_lines` draws `width` wide: all of it a meter's, its padding too.  The cells are
    equally wide, the last ending at `width`, what does not divide evenly between them."""
    columns = usage_columns(width)
    each = width // columns         # a cell and the two blanks before it
    first = 3 + n * (width - each) // max(1, columns - 1)
    return first, first + each - 3


def barred(left, said):
    """Whether `usage_lines` draws a meter (left, said), as `usage_cells` says them, with a bar:
    a share left, or 0 where it says `0% left`."""
    return bool(left) or left == 0 and said.endswith("% left")


def usage_lines(cfg, width, lit=None, rows=None, ending=None, cells=None):
    """The cached weekly allowances as a grid, without probing adapters or spending a reset:
    each subscription (`usage_cells`), as many to a line as `usage_columns` fits, by its label,
    a meter -- the bar (terminal.share_parts), full for what is left -- and what its cell says.
    One whose login ends soon (`login_notes`) or needs a price fills amber, and `lit`, from 1, the
    one the pointer or the highlight is on, is on the selection over its whole cell, as any cell
    is lit (terminal.selected), every colour in it kept.  The rest is said under the grid
    (`usage_notes`).  What each cell says is whole: the labels give way to it, and a width
    with no room for a label beside it has no grid (`[]`), the screen saying the readings
    (`usage_summary`).  `ending`, `login_notes` of `rows` where the caller has read them already;
    `cells`, `usage_cells`' answer already in hand, or with gliding meters at their frame's
    reading (`gliding`)."""
    rows = usage_rows(cfg) if rows is None else rows
    found = [(*cell[:3], terminal.plain(cell[3]))
             for cell in (usage_cells(cfg, rows=rows) if cells is None else cells)]
    if not found:
        return []
    columns, room = usage_columns(width), usage_cell(width, 0)[1] - 2

    # what a cell says beside its label: its meter at the least, four cells, then its share.  On
    # the grid no reading moves a column: where meters share a line `empty until Sat 22:59` always
    # has its room, and what says more in place of a bar, as a balance does, cuts its own label
    needs = [terminal.cells(said) + (6 if barred(left, said) else 0) for _, _, left, said in found]
    said_room = max([21 if columns > 1 else 1] + [
        need for need, (_, _, left, said) in zip(needs, found) if barred(left, said)])
    label_room = min(12, room - 2 - said_room,
                     max(terminal.cells(terminal.plain(label)) for _, label, _, _ in found))
    labels = [min(label_room, room - 2 - need) for need in needs]
    if min(labels) < 1:
        return []
    # what the label, two blanks on each side and `100% left` leave, but four cells at the least
    meter = max(4, room - label_room - 13)
    share = room - label_room - meter - 4        # it ends with its cell
    ending = login_notes(rows) if ending is None else ending
    lines = []
    for start in range(0, len(found), columns):
        line = ""
        for number, (_, label, left, said) in enumerate(found[start:start + columns], start + 1):
            ends, _, plan = ending[number - 1]
            warn = ends or (plan and number <= len(rows) and money.plan_before(
                cfg, rows[number - 1][0], rows[number - 1][3], plan, rows[number - 1][2]))
            shown = terminal.cut(terminal.plain(label), labels[number - 1])
            text = shown + " " * (labels[number - 1] - terminal.cells(shown) + 2)
            if not barred(left, said):  # no meter: `empty until`, or why there is none, or credits
                text += said if left == 0 and not warn else terminal.styled(
                    said, "amber" if warn else "spent" if said.startswith("empty") else "dim")
            else:
                full, rest = terminal.share_parts(left / 100, meter)
                text += ((terminal.styled(full, "amber") if warn else full)
                         + terminal.styled(rest, "border") + "  " + said.rjust(share))
            first, _ = usage_cell(width, number - 1 - start)
            line += " " * (first - 1 - terminal.cells(line)) + text
        if start + columns <= len(found):  # a full line ends at the edge, whatever it says
            line += " " * (width - terminal.cells(line))
        if lit and start < lit <= start + columns:
            line = terminal.selected(line, *usage_cell(width, lit - 1 - start))
        lines.append(line)
    return lines


def login_notes(rows, now=None):
    """Of each of `rows`' (`usage_rows`') login, in one read of the logins, so all three are
    always one login's: when it ends while that is within logins.WARN_WITHIN or past, `ends Mon
    26 Oct 04:47 (in 2 days)` (logins.ending), its meter amber meanwhile, else None; its email as
    kept, None where what is kept is no text or only spaces; and its plan (usage.plan_on)."""
    now = time.time() if now is None else now
    found = logins.read()
    notes = []
    for name, _, prov, account in rows:
        login = found.get(name)
        login = login.get(account or config.DEFAULT_ACCOUNT) if isinstance(login, dict) else None
        login = login if isinstance(login, dict) else {}
        email = logins.email(login)
        notes.append((logins.ending(login, now),
                      email if isinstance(email, str) and email.strip() else None,
                      usage.plan_on(prov, login.get("plan"), login.get("replaced_at"))))
    return notes


def ending_note(email, when):
    """What a screen says of a login ending `when` (login_notes), naming `email` where given:
    `login owner@acme.test ends Mon 26 Oct 04:47 (in 2 days)`."""
    return " ".join(filter(None, ("login", email, when)))


def price_note(cfg, provider, before, plan):
    """Why a login is asked for its price: its plan changed from `before` to `plan`."""
    return (f"plan changed from {terminal.plain(plan_name(cfg, provider, before))} "
            f"to {terminal.plain(plan_name(cfg, provider, plan))}")


def _writes(text):
    """Whether the screen's stream writes `text`: JSON keeps a lone surrogate, which a stream
    escaping surrogates writes as the byte it stands for and any other refuses, ending the menu."""
    try:
        text.encode(sys.stdout.encoding or "utf-8", sys.stdout.errors or "strict")
    except UnicodeEncodeError:
        return False
    return True


def meter_spots(width, rows, first):
    """Each meter on the grid `usage_lines` draws from line `first`, on ak and `c` alike.
    Its whole cell is a row of its own (`terminal.under`), its subscription's on every draw."""
    columns, spots = usage_columns(width), {}
    for index, row in enumerate(rows):
        line, column = divmod(index, columns)
        meter = ("usage", subscription(row))
        spots.setdefault(first + line, (None, []))[1].append(
            (*usage_cell(width, column), meter, meter))
    return spots


def limit_notes(cfg, name, prov, now):
    """What provider `name`'s reading `prov` says of its limits, (worth, note) each in the order
    a line reads them (`fitting`), each where it applies: the credits it holds, when its week
    resets and what each cap its provider names has left, the resets in hand (`in_hand`), each
    cap config.toml claims that differs (`scoped_notes`), its 5-hour window (`session_note`), why
    a probe beside its week failed (`fault`) and how old the reading is (`usage.as_of`); for one
    with no week or credits, why (`unread`), what each cap its provider names has left and its
    5-hour window, read apart from any week.  A lit meter's lines say them (`usage_notes`), and
    so do the lines under Subscriptions' table."""
    week, why, readable, age, credits, _ = reading(cfg, name, prov, now)
    named, claimed = scoped_notes(cfg, name, readable, week)
    # a cap its provider names is one note with the reset time, or with why there is no week to
    # reset: it gives way only with it
    first = (0, " · ".join(filter(None, (resets_note(week, now) if week else "" if credits else why,
                                         *named))))
    session = session_note(prov, now) or (0, "")
    notes = [first, session] if week is None and not credits else [
        (-1, credits), first, (1, in_hand(prov)),
        *((3, note) for note in claimed),
        session, (1, fault(prov) if week else ""), (1, age)]
    # each on one line a screen can draw, whatever a model's or cap's name or an error holds
    return [(worth, shown) for worth, note in notes if (shown := terminal.plain(note))]


def usage_notes(cfg, number, room, now, rows, ending=None):
    """What a screen says of subscription `number`, from 1, while the pointer is on its meter: its
    label; what its login says, in amber that it ends soon and a price it needs, else its email
    (`login_notes`); and `limit_notes`, the resets in hand in `info`; (worth, note) each, for
    `joined`.  In a line of `room` cells the label gives way past the notes but before a login that
    ends soon; `rows` as `usage_cells`', and `ending` as `usage_lines`'."""
    name, label, prov, account = rows[number - 1]
    hand = in_hand(prov)
    when, email, plan = (login_notes(rows[number - 1:number], now) if ending is None
                         else ending[number - 1:number])[0]
    # these are written as kept, and what the screen's stream cannot write would end the menu
    email = email if email and _writes(email) else None
    login = when and ending_note(email, when)
    before = money.plan_before(cfg, name, account, plan, prov)
    asked = before and "needs you: enter its price"
    why = before and price_note(cfg, name, before, plan)
    why = why if why and _writes(why) else None
    # each note styled as it is made: an email is any text, so no note is known by its words
    told = [(worth, terminal.styled(note, style)) for worth, note, style in (
        (-2, login, "amber"), (-2, login and "click to log in again", "dim"),
        (-2, asked, "amber"), (-1, why, "dim"),
        (-2, not (login or asked) and email, "dim")) if note]
    limits = [(worth, terminal.styled(part, "info") if part == hand else _note_styled(part))
              for worth, part in limit_notes(cfg, name, prov, now)]
    # a login ending is kept before the label, which the lit cell above already shows; a label
    # too long for the line gives way, as in its cell
    held = terminal.cells(login or asked or "")
    return terminal.cut(label, room - (held if held <= room else 0)), told, limits


def joined(notes, room):
    """`notes` (`usage_notes`) on one line of `room` cells, giving way one by one, the least worth
    keeping first (`fitting`)."""
    return terminal.styled(" · ", "dim").join(fitting(notes, room))


def usage_detail(cfg, number, width=None, now=None, rows=None, ending=None):
    """What `c`'s one line under its meters, `width` wide, says of subscription `number` while the
    pointer is on it: its `usage_notes`, the label first, the login's the last to give way."""
    now = time.time() if now is None else now
    rows = usage_rows(cfg) if rows is None else rows
    if not 0 < number <= len(rows):
        return ""
    room = 10 ** 6 if width is None else width - 4
    label, told, limits = usage_notes(cfg, number, room, now, rows, ending)
    return label + "  " + joined(told + limits, room - terminal.cells(label))


def meter_lines(cfg, number, widths, layout, now, rows, ending):
    """The main screen's two lines at the top while the pointer or the highlight is on a meter,
    each thing where `crew_lines` has a row's: its label, bold, and what its login says, then its
    limits, in line one where the login says nothing.  Where either would not be whole there,
    both are as `c`'s one line: two cells in, the notes two after the label."""
    label, told, limits = usage_notes(cfg, number, layout - 4, now, rows, ending)
    first, second = (told, limits) if told else (limits, [])
    at, left = top_names(widths, layout)
    if (terminal.cells(label) > left
            or any(len(fitting(notes, layout - at - left - 2)) < len(notes)
                   for notes in (first, second))):
        at, left = 2, terminal.cells(label)
    return [(" " * at + _styled_cell(head, left, "bold") + "  "
             + joined(notes, layout - at - left - 2)).rstrip()
            for head, notes in ((label, first), ("", second))]


def run_state_word(state, now=None):
    """The listings' word for a run, read from terminal.STATE_STYLES.

    Shares `task_projection` with the bar: an active worker reads `working` and a run
    waiting out spent model usage `out of usage`; a queued, stalled or paused run reads `waiting`
    (with `waiting_login` keeping its specific login sentence first); an interruption, a
    FAIL, an unscheduled error, a `blocked` and an `exhausted` run nothing resumes read
    `needs you`; a run that passed, one stopped on purpose, or a merge wait the tick no
    longer admits reads `done`.
    """
    if state.get("state") == "waiting_login":
        return staffing.waiting_word(state)
    projected = task_projection(state, now=now)
    if projected is not None:
        if projected[1] == "spent":
            return "out of usage"
        return "waiting" if projected[1] == "waiting" else "working"
    if transitions.needs_recovery(state) or state.get("state") in record.FAILED:
        return "needs you"
    return "done"


def run_age_secs(state):
    """The seconds the age column and the follow header read for a run."""
    started = state.get("started_at")
    ended = state.get("finished_at")
    if transitions.needs_recovery(state):
        started = state.get("interrupted_at") or started
        ended = time.time()
    elif state.get("state") in record.ACTIVE or transitions.landing_line(state):
        ended = time.time()
    if not started or not record.finite_number(started) or not record.finite_number(ended):
        return 0.0
    return max(0.0, ended - started)


def table(rows):
    """The same six columns as the sessions, with details below on a phone."""
    print("\n".join(terminal.seats(rows, terminal.width())))


def tidy_log(notice):
    """The log the menu hands what it does by itself as it opens (`watch.resume_after_boot`): each
    line goes to the tick's log (`watch.note`), and a warning -- a line opening with WARN, as every
    one of ak's does -- to `notice` as well; the rest asked nothing of the owner.  A line the log
    cannot take is the owner's to read instead, and the boot resume goes on with its turns."""
    from . import watch    # here, not at the top: watch imports this module

    def log(line):
        try:
            watch.note(line)
        except OSError as exc:
            return notice(f"WARN not logged ({exc}): {line}")
        if line.startswith("WARN"):
            notice(line)
    return log


def show_notices(messages):
    """Read warnings, a job's results and an update's lines once, before the main screen clears
    them: on the screen the menu holds, in the note frame (`pause`); elsewhere printed whole at
    words."""
    said = [message.replace(os.path.expanduser("~") + "/", "~/") for message in messages]
    if not terminal.taken():
        said = [" " + part for message in said for part in terminal.wrap(
            message, terminal.width() - 1)]
    if said:
        pause(*said)


# The rows under the models, each running its own step.  Owner, 10 Nov 2026: "Remove the weekly
# audit feature for now. Dont delete it, but remove it."  `Weekly audit` (AUDIT), its value
# audit_value's, stood between `Notifications` and `Machines`.
CONFIG_ROWS = ("Models", "Subscriptions", "Notifications", "Machines", "Limits",
               "Continue after safety pause", "Your runs")
AUDIT = ("row", "Weekly audit")  # on or off, and the models its seat takes (config.audit)
MACHINES = ("row", "Machines")
LIMITS = ("row", "Limits")       # config.POLICY's numbers (config_limits)
SAFETY_PAUSE = ("row", "Continue after safety pause")  # flipped in place: one value, no page
SAFETY_PAUSE_NOTE = ("On, ak declines a safety pause's model switch and the seat continues; off, "
                     "it waits for you.")     # its line under it
YOUR_RUNS = ("row", "Your runs") # the tables of your own runs (your_runs_screen)
GRID = "usage", "model", "effort"    # what a row over Apply's panel is: a meter, a model, its efforts
# The config.POLICY numbers on `Limits`: each one's name there, how `Limits`' value on `c` says
# it, before the number and its unit after, None where `c` leaves it out, and the steps ← and →
# move it through (limit_step), None where they count by one from 0 with no top, as config.toml
# has none.  `c`'s line holds the first four at the widest layout, a fifth passing it.
# Owner, 3 Nov 2026: the keys' own names were unclear to users; 5 Nov 2026: "The executor cap
# moves in steps of 100, the orchestrator's in steps of 25."; 22 Nov 2026: "Let the page count on."
LIMIT_NAMES = {"review_rounds": ("Review rounds", "review", "rounds", range(0, 6)),
               "executor_lines": ("Max lines per executor task", "executor", "lines",
                                  (*range(0, 1001, 100), "no limit")),
               "orchestrator_lines": ("Max lines per orchestrator task", "orchestrator", "lines",
                                      (*range(0, 201, 25), "no limit")),
               "extra_rounds": ("Extra rounds with two or fewer findings left", "extra", "rounds",
                                None),
               "rescope_findings": ("Rescoping threshold", None, None, None)}
# What a subscription offers on its row of `Subscriptions`, each where it applies
# (subscription_acts): one for each kind of reset, so a press says what it spends before it does.
# Its line opens lit on `sign in` or `keep`, else on a price offered, and on nothing else: `reset`
# spends at once (config_spend_reset), so Enter lands on it only after a move or a click there.
SUBSCRIPTION_ACTS = {"login": "sign in", "price": "price", "keep": "{} is what I pay",
                     "other": "another price", "spend": "reset {}", "remove": "remove"}


def act_word(choice):
    """A subscription act's word, naming the kind of reset it spends."""
    return terminal.plain(SUBSCRIPTION_ACTS[choice[0]].format(choice[1] or ""))


def company_name(cfg, provider):
    """What `+ add a subscription` heads `provider`'s with: its company, else its own name."""
    return config.COMPANIES.get(provider) or config.provider_name(cfg, provider)


def plan_name(cfg, provider, plan):
    """What a screen calls `plan` of `provider`, one `login-end` names: the `plan_name` of the
    harness that signs its logins in (`logins.harness`), else `plan` itself."""
    return harness_plugin(logins.harness(cfg, provider)).plan_name(plan)


# What `− remove` asks, and what it means; then the same about one subscription of a provider.
REMOVE_PROVIDER_ASK = ("Remove {} and its models?",
                       "Its models leave the config, and its logins are signed out on this machine.")
REMOVE_SUBSCRIPTION_ASK = ("Remove {}?",
                           "Nothing new starts on it, and its login is signed out on this machine.")
# `c`'s cells along a model's row: each role's mark, 0 to 2, and beside it that role's effort, 3
# to 5 (config.ROLE_EFFORTS's order), the owner's pick of 24 Oct 2026 (config_columns).
CONFIG_ORDER = (0, 3, 1, 4, 2, 5)
APPLY_KEY = "a apply to current sessions"     # new seats' `c` alone: a seat's marks are its own
CONTINUE_KEY = "w {} continue with"     # `c`'s on a model, not the born row's: `▒`'s legend
ROLE_MARKS = ("●○■□▒—", "*.x.%-")     # `c`'s (orch.role_texts), then without UTF-8; last is barred
KEEP_ORCHESTRATOR = "Keep an orchestrator selected."     # `c`'s of a press taking out one that stays
SWITCH_ASK = "Move {} to {}?"
SWITCH_MEANS = "Its conversation goes on."
MOVE_ASK = "Restart {} on {}?"
MOVE_MEANS = {True: "It keeps its conversation.",
              False: "It starts a new conversation, handed the one it had."}
RESTART_ASK = "Restart {} on {} at {}?"   # what a move of a seat's orchestrator at an effort asks
# Every effort word, weakest first -- the widest list a manifest names --
# so a new model id that does not take its model's effort takes the nearest one it does.
EFFORT_RANK = ("none", "minimal", *config.EFFORTS)
ADD_STEPS = ("model", "effort")   # `add a subscription`'s lists, each opening under the last


def config_models(cfg):
    """The offered models in the order the `c` screen lists them: config.offered's, under their
    harnesses."""
    return config.offered(cfg)


def model_heading(harness):
    """The same heading over the models on `c` and `n`: their harness's name, bold."""
    return terminal.styled(config.harness_name(harness), "bold")


def efforts_saved(cfg, name, selected, steps):
    """Seat `name`'s efforts with each (model, key, effort) of `steps` set (_stepped), saved
    to its record at once and into `selected`, the model entries left alone.  Each is set on the
    record as it stands, under its lock (config.change_session), so a key saved since is kept;
    a model it holds none for starts from its entry's.  What to say under the rows, or ""."""
    try:
        seat = config.resolve_session(name)     # a screen open across a rename has the old name
        saved = config.change_session(seat, lambda record, _now: _stepped(cfg, record, steps))
    except (config.Error, OSError) as exc:
        return f"session: {exc}"
    if saved is None:
        return f"session: {name} has no saved models"
    if selected is not None:
        seat_read(cfg, seat, selected)
    return ""


def _stepped(cfg, record, steps):
    """`record` with each (model, key, effort) of `steps` set: the one effort it ticks the model at
    in that role (role_choices.lone) moved there, else its own set (_set_effort), the
    rest kept on an effort's own (orchestrating_at); one holding none starts from its entry's."""
    efforts, field = dict(record.get("efforts") or {}), role_choices.FIELD
    for model, key, effort in steps:
        role = next(role for role, own in config.ROLE_EFFORTS.items() if own == key)
        if role_choices.lone(cfg, record, role, model) is not None:
            ticks = {**record[field][role], model: [effort]}
            record = {**record, field: {**record[field], role: ticks}}
            continue
        efforts[model] = dict(efforts.get(model) or config.efforts_of(cfg["models"][model]))
        _set_effort(efforts[model], key, effort,
                    config.ROLE_EFFORTS.values() if key == "effort" else ())
    return {**record, "efforts": efforts} if efforts else record


def roles_saved(cfg, name, selected, change):
    """Seat `name`'s record as `change` makes it, (record, why not), of the record and the
    config as they stand, saved at once (config.change_session), waited on as `saving <seat>'s
    roles` (_saving): nothing else the screen holds is written, so another window's save since
    stays.  `selected` then holds the record as the screen reads it
    (seat_read); a refusal or a save that fails leaves all alone.  What to
    say under the rows, "", Unchanged where the record stood so already, as another window may
    have made it meanwhile, or None where `change` refused unsaid."""
    seat = config.resolve_session(name)     # a screen open across a rename has the old name
    note, same = "", False

    def judged(record, now):
        nonlocal note, same
        changed, note = change(record, now)
        if note != "":
            raise config.Error(note)
        same = changed == record
        return changed
    try:
        saved = _saving(lambda: config.change_session(seat, judged), f"saving {name}'s roles")
    except config.Error as exc:
        return (None if note is None else exc.args[0]
                if exc.args and isinstance(exc.args[0], orch.RoleRefusal) else str(exc))
    except OSError as exc:
        return f"session: {exc}"
    if saved is None:
        return f"session: {name} has no saved models"
    seat_read(cfg, seat, selected)
    return Unchanged() if same else ""


def marks_read(cfg, session, selected):
    """`selected` as `c` reads it before each draw: seat `session`'s record over `cfg`
    (seat_read), else new seats' [defaults], which a page or a save that took a model out moved,
    a role they dropped going."""
    if session:
        seat_read(cfg, session, selected)
    else:
        selected.clear()
        selected.update(copy.deepcopy(cfg["defaults"]))


def seat_read(cfg, name, selected):
    """`selected` as seat `name`'s record reads over `cfg` now, as `c` reads it each tick; kept
    as it was where the record will not read, until it reads again."""
    try:
        current = config.load_session(cfg, name, required=False)
    except (config.Error, OSError):
        return
    if current is not None:
        selected.clear()
        selected.update(current)


def named(row):
    """A row's model and its effort.  A model's name or a config's effort may hold control
    characters: none reaches the terminal (terminal.plain), each made plain on its own, so an
    escape one leaves open cannot take the other."""
    return " ".join(filter(None, (terminal.plain(row[key] or "") for key in ("name", "effort"))))


def packed(parts, gap, room):
    """`parts` on as few lines of `room` cells as hold them, `gap` between two on one line; a
    part too long for a line of its own goes on at its words (terminal.wrap), never past `room`,
    where the terminal would break it mid-word."""
    lines = []
    for part in parts:
        if lines and terminal.cells(lines[-1] + gap + part) <= room:
            lines[-1] += gap + part
        else:
            lines += (terminal.wrap(part, room, spaced=True)
                      if terminal.cells(part) > room else [part])
    return lines


@terminal.clicks_its_own
def your_runs_screen(cfg):
    """`Your runs` on `c`, `config · your runs`: the lines
    `ak models` prints (own.lines) for the team the page's own marks make, as it opens those
    `c` draws, read as `config · limits` reads history
    (matrix.counted) without touching the network.
    ↑/↓, k/j and the wheel move the highlight through the models' rows, from the first, and the
    pointer onto a row's mark that a click acts on (not the orchestrator drawn in use,
    own.same_orchestrator), the pointer off those marks (on that mark, a model's name, numbers,
    folded line or off the rows) putting it out; the page follows it no
    further than it must (matrix_page), but to the team line on the first row and the foot on
    the last, at any size; where the first row and the team line, or the last row and the foot,
    pass the page, ↑ on the first turns up to the first line and ↓ on the last on to the foot's
    last line, the highlight out, the other key turning back before the highlight moves again,
    and keys that change the row doing nothing while turned off it.  Space, or a click on its
    mark, on a row whose first line the drawn body holds, not turned past it, and so the key
    line naming `␣ mark` there alone, flips the page's own mark of it
    (own.flip), any row, a model config.toml no longer holds too; the page then counts for the
    team so marked, the history read once, its first line naming them `Marked together` while
    they are not those it opened with, and the highlight stays on its row, kept though no task
    or use holds it, as the team now's rows are.  Nothing is written: Esc forgets the page's
    marks.  Enter, and a click off a row's mark, do nothing;
    Esc goes back.
    The warm server's word (_HubWake) draws it again over config.toml and its marks as they
    then read, the marks pressed kept and the highlight on its model, reading any new kept count.
    Its config is held as `c` holds its own (holding), and what was held before is held again
    after."""
    global _held
    outer, _held = _held, (cfg, NOT_READ)
    try:
        with _HubWake() as hub:
            _your_runs(holding(cfg), hub)
    finally:
        _held = outer


def team_over(cfg, selected):
    """The team of the marks `selected` over `cfg`, as matrix.team_now has it, what `your runs`
    and `config · limits` open on for new seats' [defaults]; and the marks `your runs` opens
    with, its models drawn in use: a role with none marked constrains nothing (own.ours), so
    what is marked on screen always matches what is counted."""
    now = matrix.team_now(cfg, selected)
    return now, {role: {one: True for one, drawn in team.items() if drawn}
                 for role, team in now.items()}


def _your_runs(cfg, hub):
    """your_runs_screen's page over `cfg`, read until Esc, woken by `hub`."""
    from . import own     # here, not at the top: own imports menu
    title = "config · your runs"
    clock = motion.Clock(page=True)
    # The page's own marks, never written, so a look at how another model did changes no run.
    # The owner, 8 Dec 2026: "I notice right now when I select models in the "your runs" page
    # then the models in the config page change as well [...] dont let this be the case. The two
    # should not be linked."
    now, opened = team_over(cfg, cfg["defaults"])
    marked = opened
    pressed = {}     # each mark pressed here, (role, model at its effort): whether it is on
    got, stamp = kept_count.read()
    if got is None:
        snapshot = copy.deepcopy(cfg)   # Esc can hand cfg back to c before the reader even starts
        try:
            got, stamp = waited(lambda: kept_count.build(snapshot), title, doing=RUNS_DID, handoff=True)
        except Back:
            return
    (plans, own_teams, worked), paid = got, money.month(cfg, got[0])

    def page(mine, at):
        """`mine`'s lines with row `at` highlighted, and where each row is."""
        return own.lines(mine, cfg, terminal.layout_width(), paid, at, marked != opened)

    def team():
        """The tables of the page's visible marks, the team now's rows first in its order."""
        return own.by_role(own_teams, marked, worked, cfg, now)

    def model(tables, at):
        """Row `at`'s role and model at its effort in `tables`, as presses and the highlight
        find it again."""
        return at[0], *(tables[at[0]][at[1]][part] for part in ("harness", "model", "name",
                                                                 "effort"))

    def laid(at):
        """The tables, their rows and the row of `at`'s model on the page drawn, else the first:
        none where every model is held at no effort and none did enough tasks (own.by_role), the
        highlight then on no row, which Space and the arrows leave there."""
        tables, focused = team(), at and model(mine, at)
        rows = list(dict.fromkeys(row for row, _ in page(tables, None)[1].values())) or [None]
        return tables, rows, next((row for row in rows
                                   if row and model(tables, row) == focused), rows[0])

    mine, rows, here = laid(None)
    # One page: no row opens a page of its own, as marking a model in another role shows every
    # row under it.  The owner, 8 Dec 2026: "not a big fan of this view I have to say. and I also
    # dont really like that the page is able to go multiple layers deep."
    # 9 Dec 2026: Your runs is read-only; c -> Models is the single place turning models on/off, so p models was removed.
    def offered(at):
        """Whether row `at` is one a press may mark: any but the orchestrator drawn in use
        (own.same_orchestrator)."""
        return at is not None and not own.same_orchestrator(at[0], mine[at[0]][at[1]])

    def marks(at, turned, placed):
        """Whether Space marks row `at`, and so the key line names `␣ mark`: one offered, the page
        not `turned` past it and its first line (mark and name) in the body `placed` drawn.  The
        pointer putting the highlight out (terminal.away) changes neither: the next key only
        brings it back (terminal.unseen), and a key line changing as the pointer moves would slide
        `esc back` from under it."""
        return offered(at) and not turned and any(row == at and line == 0
                                                  for row, _, line in placed.values())

    def keys(mark):
        """The key line, naming `␣ mark` where `mark`."""
        return terminal.keys("esc back", space="mark" if mark else None, enter=None,
                             move=("move",))

    top, past = 0, 0
    while True:
        terminal.rows_are({row: model(mine, row) for row in rows if row})
        was = bool(past)
        # laid out with `␣ mark`'s room on a row offered it, named or not: laid out without it,
        # the row's mark could come onto the page and need the room back
        room = keys(offered(here))
        lines, places = page(mine, None if terminal.away() or was else here)
        fits = max(0, page_room((), room))
        # a row both first and last shows the team line, as the page opens
        want = 0 if here == rows[0] else len(lines) if here == rows[-1] else top
        base = matrix_page(lines, places, here, want, (), room)[0]
        # the pages ↑ on the first row and ↓ on the last turn to: first line and last
        start = 0 if here == rows[0] else base
        end = max(base, len(lines) - fits) if here == rows[-1] else base
        past = min(max(past, start - base), end - base)
        top = base + past
        if bool(past) != was and not terminal.away():
            lines, places = page(mine, None if past else here)
        placed = page_places(places, top, fits)
        spots = terminal.frame(title, lines[top:top + fits], keys(marks(here, past, placed)),
                               places=placed, drawn=lambda: clock.drawn((), None))
        key = (terminal.read_key(None, hub.fd) if clock.wait() is None
               else moving(clock, hub.fd, timeout=TICK))
        if key is None:
            fresh = hub.drain()
            if fresh:     # config.toml as it now reads
                cfg = _reread(cfg)
                now, opened = team_over(cfg, cfg["defaults"])
                marked = opened    # each mark pressed here put back as last pressed, in order
                for (role, *one), on in pressed.items():
                    # Selecting an orchestrator also clears its other opening marks.
                    if role == "orchestrator" or bool(marked[role].get(tuple(one))) != on:
                        marked = own.flip(marked, role, own.model_row(one))
            updated, stamp = kept_count.read(since=stamp)
            if updated is not None:
                plans, own_teams, worked = updated
            if fresh or updated is not None:
                paid = money.month(cfg, plans)
                mine, rows, here = laid(here)
            continue
        act, step = key.char if key.name == "char" else key.name, 0
        if act in ("click", "point") and (spot := terminal.under(key, spots)).what is not None:
            here, past = spot.what, 0
            if act == "click":      # on its mark (own.lines): the rest is blank space
                act = "space"
        elif act == "click":
            act = {"esc": "back", "␣": "space"}.get(spot.cell, spot.cell or "")
        elif step := terminal.step(key):
            if past or step < 0 and top > start or step > 0 and top < end:
                lo, hi = (start - base, 0) if (past or step) < 0 else (0, end - base)
                past = min(hi, max(lo, past + step * max(1, fits)))
            else:
                here = rows[min(max(rows.index(here) + step, 0), len(rows) - 1)]
        if act == "point":
            continue
        if act in ("esc", "eof", "back"):
            return
        clock.settle()
        # any other key, Enter too, leaves the page as it was, as does Space where the key line
        # names no `␣ mark`
        if act != "space" or not marks(here, past, placed):
            continue
        role, row = here[0], mine[here[0]][here[1]]
        after = own.flip(marked, role, row)
        if after != marked:
            pressed.pop(pressing := model(mine, here), None)     # replayed after every other
            pressed[pressing] = bool(after[role].get(pressing[1:]))
            screen, width = terminal.on_screen(), terminal.width()
            blink([(at, 1, terminal.layout_width(width)) for at, (what, *_) in spots.items()
                   if what == here and at <= min(terminal.height(), len(screen))
                   and terminal.cells(screen[at - 1]) <= width])
            marked = after
            mine, rows, here = laid(here)


def _review_barred(cfg, name):
    """Whether `name` may not review: barred by its harness manifest (`staffing.barred_reviewer`),
    or that manifest is unreadable."""
    try:
        return bool(staffing.barred_reviewer(cfg, name))
    except config.Error:
        return True


def config_columns(cfg, selected, name, pool=False):
    """The cells the keys stop on along `name`'s row of `c`, in CONFIG_ORDER: each role's mark
    of `selected` and, where it is marked, that role's effort beside it.  A role it continues
    with shows its effort as a marked one does."""
    # 9 Dec 2026: barred reviewers show dim — and are skipped unless already marked in a legacy record.
    texts = orch.role_texts(selected, name, ROLE_MARKS[0], config.offered(cfg), pool=pool)
    barred = texts[2] not in "■▒" and _review_barred(cfg, name)
    return tuple(number for number in CONFIG_ORDER
                 if number < 3 and not (number == 2 and barred)
                 or number >= 3 and texts[number - 3] in "●■▒")


def _model_folded(places, mine):
    return len(mine) >= 4 and not places[mine[0]][1]


def _role_lined(places, shows, was, here, column, act, top, first, on_page):
    """Take the next role before accepting matrix_key's page or row change. When the wheel
    has hidden the current role, ↓ still takes the next one and ↑ turns back to it."""
    if not (way := {"up": -1, "k": -1, "down": 1, "j": 1}.get(act)):
        return here, column, top
    for row in (was, here):
        if row[0] != "model" or row == was and way < 0 and not on_page:
            continue
        mine = [line for line, (at, _) in places.items() if at == row]
        if not _model_folded(places, mine):
            break
        # A mark can take the keys even when neither it nor its effort takes a click.
        for role in shows[row[1]][::way]:
            if role < 3 and (row != was or (role - column % 3) * way > 0):
                # The name takes the top line, even on a page turned down to `in use`.
                return row, role + (3 if column >= 3 else 0), min(first if row == was else top, mine[role])
    return here, column, top


def _model_keyed(places, here, column):
    """Line index(es) within `here` in `places` that `matrix_page` keeps visible for `column`."""
    if here[0] != "model":
        return None
    mine = [line for line, (row, _) in places.items() if row == here]
    folded = _model_folded(places, mine)
    at = 1 + column % 3 if folded else 0
    return (at, len(mine) - 1) if len(mine) > (4 if folded else 1) else at


def _model_status(line, last, status, room):
    """Two spaces past both the text and the last cell a press can act on."""
    shown = line.rstrip()
    after = shown + " " * max(2, last + 2 - terminal.cells(shown)) + status
    return after if terminal.cells(after) <= room else None


def _model_note(selected, name, spent):
    """What the marks of a seat a tick moved leave unsaid (orch.role_texts): the model it runs is
    `in use`, its main why not, in a seat row's own words (`progress`)."""
    main, runs = selected.get("back_to"), selected["orchestrator"]
    if not main or main == runs:
        return ""
    if name == runs:
        return "in use"
    if name == main and spent:
        when = back_at(spent.get("resets_at"))
        return "out of usage" + (f"{terminal.separator()}back {when}" if when else "")
    return ""


def config_body(cfg, at=None, column=0, selected=None, providers=None, moves=None,
                rows=CONFIG_ROWS, shows=None, room=None, in_use=None, boxes=None, pool=False,
                kept=()):
    """The `c` screen's lines, and where its rows sit on them: {line: (row, cells)}.

    Every offered model once, under its harness's name (model_heading), a line each: label,
    the three role marks of `selected` -- a session's record, whose missing reviewers are its
    workers -- each marked one followed by the effort the model runs that role at
    (config_columns): words, ranges or their count (effort_row.cell).  With
    no `selected` the marks are new seats'; `moves` gets marks' and efforts' clock moves.
    A model `providers` read as spent is dim.  Then `Models`,
    `Subscriptions`, `Notifications`, `Machines`, `Limits`, `Continue after safety
    pause`, what it does under it, and `Your runs`, with their values, as a page's rows
    (page_body), unless `rows` is empty (a session's screen).  A row is `("model", name)`
    or `("row", one of CONFIG_ROWS)`, so a model that
    happens to be called `Notifications` is still a model; `at` is the highlighted one and `column`
    the cell on it the keys act on.  `cells` are a model row's (first, last, column), for a
    click, counted from 1 as the terminal counts: every mark and effort a press acts on
    (cell_acts) or says why not (flip_mark), never its label.  Names take max(widest, width // 5)
    and the roles share the rest evenly, folding under the name when they do not fit.
    A seat's efforts are its record's
    (config.at_efforts).  `in_use` records the running status by model row and line within it,
    so it follows the row even when meters scroll with the page.  `boxes` gets drop_list.laid's
    cell but its row for each role's efforts by (model, mark's column), `c`'s harnesses' by name.
    `kept`, {(model, column): efforts}, is what some of Apply's sessions keep: open here, `−`.
    `c` names each harness that stands (_stood), one with no model too.
    """
    room, marks = (terminal.layout_width() if room is None else room), ROLE_MARKS[not terminal.utf8()]
    names = config_models(cfg)
    selected, pool = (selected, pool) if selected else (cfg["defaults"], True)
    if shows is None:
        shows = {name: config_columns(cfg, selected, name, pool=pool) for name in names}
    chosen = [role_choices.marked(cfg, selected, role) for role in config.ROLE_EFFORTS]
    models = cfg["models"]
    levels = {name: effort_levels(models[name], cfg) for name in names}
    labels = {name: terminal.plain(config.model_name(cfg, name)) for name in names}
    left = max(room // 5, 2 + max(map(terminal.cells, labels.values()), default=0))
    share = (room - left) // 3 - 2       # two spaces before each role
    head = max(map(terminal.cells, orch.ROLE_HEADS))
    word, count = effort_row.widths(levels.values())
    folded = share < max(head, 3 + max(word, count))
    if folded:
        left = room
        head_width = max(1, min(head, room - 9 - count))
        share = room - 6 - head_width    # indent, head, gap
    width = (3,) * 3 + (share - 3,) * 3
    lines = [] if folded else [Heads(terminal.styled(" " * (left + 3) + "  ".join(
        terminal.pad(head, share) for head in orch.ROLE_HEADS).rstrip(), "dim"))]
    places = {}
    for harness in (_stood or config.model_harnesses(cfg)) if rows else dict.fromkeys(
            models[name]["harness"] for name in names):
        heading, lit = model_heading(harness), at == ("harness", harness)
        if rows:        # `c`'s own: a row, its models dropping open under it as wide as the names
            places[len(lines)] = (("harness", harness), [])
            if boxes is not None:
                boxes[harness] = 0, 1, min(left + 1, room)
        lines.append(terminal.highlight(f"{heading} {terminal.here()}", False) if lit else heading)
        for name in (name for name in names if models[name]["harness"] == harness):
            row = ("model", name)
            texts = orch.role_texts(selected, name, marks, names, pool=pool)
            spent = usage.spent_meter(cfg, name, providers) if providers else None
            shown = terminal.cut(labels[name], left - 2)
            line = "  " + (terminal.styled(shown, "dim") if spent else shown) + " " * (
                left - 2 - terminal.cells(shown))
            cells, first, parts = [], left + 1, []
            for number in CONFIG_ORDER:
                gap = 0 if number >= 3 else 2      # a role's effort beside its mark
                if folded and gap:                              # a role starts its own line
                    parts.append((line, cells))
                    last = 0
                    head = terminal.pad(orch.ROLE_HEADS[number % 3], head_width)
                    line, cells, first = "    " + terminal.styled(head, "dim"), [], 5 + head_width
                line, first = line + " " * gap, first + gap
                if number < 3 and boxes is not None:
                    boxes[name, number] = len(parts), first - 1, min(
                        width[number] + width[number + 3] + 2, room - first + 2)
                if number not in shows[name]:      # barred review mark or an open mark's effort
                    line += (terminal.toggle(marks[5], width[number], "dim") if number < 3
                             else " " * width[number])
                    first += width[number]
                    continue
                if number < 3:
                    text = texts[number]
                else:
                    role = list(config.ROLE_EFFORTS)[number - 3]
                    words = cell_efforts(cfg, selected, name, role, chosen[number - 3])
                    effort = text = effort_row.cell(words, width[number], levels[name])
                if text == marks[3] and (name, number) in kept:
                    text = effort_row.MARKS[not terminal.utf8()][2]
                keyed = at == row and number == column
                kind = ("dim" if spent or text in (marks[1], marks[3])
                        else "accent" if number < 3 else None)
                if number >= 3:
                    text = terminal.styled(text, kind) if kind else text
                    text = terminal.selected(text, 1, terminal.cells(text)) if keyed else text
                line += (terminal.toggle(text, width[number], kind, keyed) if number < 3 else
                         text + " " * (width[number] - terminal.cells(text)))
                if number < 3 and moves is not None:
                    moves.append((len(lines) + len(parts), ("mark", name, number), text,
                                  motion.toggled(text, width[number], kind, at == row, first)))
                # a mark is its whole column, an effort its own text: only cells a press answers on
                last = first - 1 + (width[number] if number < 3 else terminal.cells(text))
                if pool and number == 0 or cell_acts(cfg, selected, selected, name, number, "space",
                                                     levels[name], chosen[number % 3], pool=pool):
                    cells.append((first, last, number))
                if number >= 3 and moves is not None and len(levels[name]) > 1:
                    moves.append((len(lines) + len(parts), ("effort", name, number),
                                  effort, _effort_moves(levels[name], effort, kind, at == row, first)))
                first += width[number]
            beneath = []
            if note := _model_note(selected, name, spent):
                status = terminal.styled(note, "dim")
                if after := _model_status(line, last, status, room):
                    line = after
                else:       # too wide beside the row's cells: wrapped under them
                    beneath = [("    " + terminal.styled(part, "dim"), [])
                               for part in terminal.wrap(note, room - 4)]
                if in_use is not None and note == "in use":
                    in_use[row] = (len(parts) + (1 if beneath else 0),
                                   terminal.bright(status) if at == row else status)
            for number, (part, cells) in enumerate([*parts, (line, cells), *beneath]):
                places[len(lines)] = (row, cells)
                lines.append(terminal.highlight(part.rstrip(), number == 0, band=False)
                             if at == row else part.rstrip())
    if not rows:
        return lines, places
    try:
        pause = on_value(config.continue_safety_pause(cfg))
    except config.Error as exc:
        pause = str(exc)
    values = ("", subscriptions_value(cfg, usage_rows(cfg)), notifications_page.value(),
              machines_value(), limits_value(cfg), pause, "")
    drawn = [(("row", row), row, [(value, "muted")] if isinstance(value, str) and value else value)
             for row, value in zip(CONFIG_ROWS, values)]
    # what it does, a line of the row's own under it
    drawn.insert(CONFIG_ROWS.index(SAFETY_PAUSE[1]) + 1,
                 (SAFETY_PAUSE, None, [(SAFETY_PAUSE_NOTE, "dim")]))
    start, marked = len(lines) + 1, []
    body, spots = page_body(drawn, at, marked, room)
    places.update((start + line, place) for line, place in spots.items())
    if moves is not None:
        moves.extend((start + line, *move) for line, *move in marked)
    return [*lines, "", *body], places


def cell_efforts(cfg, record, name, role, marks=None):
    """The efforts `name`'s cell shows in `role` on `c`: those `marks` hold it at, the role's as
    `record` has them unless given, else the one it would run at, `?` where that is no word."""
    marks = role_choices.marked(cfg, record, role) if marks is None else marks
    if marks.get(name):
        return marks[name]
    entry = config.at_efforts(cfg, record)["models"][name]
    word = entry.get(config.ROLE_EFFORTS[role], entry.get("effort"))
    return [word if isinstance(word, str) else "?"]


def ticked_efforts(cfg, record, name, column):
    """The efforts `record` ticks `name` at in the role of `c`'s `column`, none where unmarked."""
    return role_choices.marked(cfg, record, list(config.ROLE_EFFORTS)[column % 3]).get(name, [])


def effort_levels(entry, cfg):
    """The efforts a model offers: config.efforts off the catalog `cfg`'s logins on its
    harness last listed (config.catalog_held), the one list a step on it walks (config_effort).  None where they
    cannot be read."""
    try:
        return config.efforts(entry.get("harness"), entry.get("model"),
                              lambda harness: config.catalog_held(harness, cfg))
    except config.Error:
        return []


def _effort_moves(levels, effort, kind, bright, word):
    """Only stepping onto the model's highest effort lights its word."""
    def start(clock, row, since, before):
        if effort == levels[-1]:
            clock.start([(row, word)], *motion.shimmering(effort, since, kind, bright))
    return start


def _saved(cfg, table, before, defaults=None):
    """Run _write_config under the page's `saving config` wait unless this thread already
    holds the lock.  A save on another thread would then wait on its own process."""
    def save():
        return _write_config(cfg, table, before, defaults)
    return save() if getattr(config._locking, "held", False) else _saving(save, "saving config")


def _write_config(cfg, table, before, defaults=None):
    """config.save, `defaults` with it; "" when it held.  One that fails puts `table` back as
    `before`, so the screen, and the menu after it, go on with what the file holds, and says
    why.  The config a screen holds (_held) is written only over the file it last read or saved,
    under the config lock so no write lands between: over one another process changed since,
    whose change a whole write would take out, nothing is written, `table` goes back as it
    does for a save that fails, and Changed is raised.  While one is held no other is written
    either: one read before it (_reread), which an act an older draw made holds, is refused
    the same way."""
    global _held
    try:
        with config._config_lock():
            if _stale(cfg):
                table.clear()
                table.update(before)
                raise Changed
            config.save(cfg, defaults)
            if _held[0] is not None:
                _held = cfg, config_mark()
    except (config.Error, OSError) as exc:
        table.clear()
        table.update(before)
        return f"config: {exc}"
    return ""


def config_effort(cfg, name, step, wrap=False, role="orchestrator", seat=None,
                  hold=(), defaults=None, save=None):
    """`name`'s effort in `role` (config.role_effort: a worker's is the effort while its own
    key is unset) one step along that model's own efforts (config.efforts), never past either
    end unless `wrap` takes it round to the other,
    and saved, a `seat`'s (record, held) to what its page holds (held_over), else to new seats'
    entry; one set to an effort it does not take lands on its first, and a worker's stepped
    onto the effort itself is unset again (_follows), while the effort's own step moves no other
    key; `hold`'s keys stay at the efforts they stand at, one that followed the effort keeping
    it.  Where the seat, or new seats' `defaults`, tick it at one effort there, that steps in its
    place; with `save`, `defaults` are a draft and every step is made in it.  The efforts are
    read now (efforts_now).  What to say under the matrix, or ""."""
    entry, key = cfg["models"][name], config.ROLE_EFFORTS[role]
    try:
        levels = efforts_now(cfg, name)
    except config.Error as exc:
        return f"config: {exc}"
    record = held_over(cfg, *seat) if seat else defaults
    shown = config.at_efforts(cfg, record)["models"][name]
    lone = role_choices.lone(cfg, record, role, name)
    current = shown.get(key, shown.get("effort")) if lone is None else lone
    at = levels.index(current) + step if current in levels else 0
    at = at % len(levels) if wrap else at
    if not 0 <= at < len(levels) or (to := levels[at]) == current:
        return ""
    if seat:
        held = seat[1]
        was = held.pop((name, key), (current,))[0]
        if to != was:       # back where it began: the record's again, whatever it holds
            held[name, key] = was, to
        return ""
    if save or lone is not None:
        changed = _stepped(cfg, defaults, [(name, key, to)])
        return save(changed) if save else defaults_saved(cfg, defaults, changed)
    before = dict(entry)
    _set_effort(entry, key, to, hold)
    return _saved(cfg, entry, before)


def efforts_now(cfg, name):
    """The efforts `name`'s entry takes as a key reads them (config.efforts), off the catalog
    already in hand (config.catalog_now): a listing never stands between the key and its frame.
    config.Error where they cannot be read."""
    entry = cfg["models"][name]
    return config.efforts(entry.get("harness"), entry.get("model"),
                          lambda harness: config.catalog_now(harness, cfg))


def effort_hold(columns, column):
    """The other visible efforts a step on `column` leaves where they stand."""
    keys = list(config.ROLE_EFFORTS.values())
    return [keys[number - 3] for number in columns if number >= 3 and number != column]


def held_over(cfg, record, held):
    """Seat `record` as its page draws it, `held`, {(model, key): (the record's effort when that
    cell was first stepped, the one held)}, over it (_stepped)."""
    steps = _held_steps(cfg, held)
    return _stepped(cfg, record, steps) if steps else record


def _held_steps(cfg, held):
    return [(model, key, now) for (model, key), (_, now) in held.items() if model in cfg["models"]]


def _wait_job(work, job, doing, after=None, back=False, body=list):
    """Run `work` under `waited`, no key leaving it unless `back`, the screen's name
    (terminal.named) and `job` in the header and `doing` beside the spinner, `body()` over it
    where no key leaves it.  No key typed at it goes on to what follows its answer, such as a
    login's own prompt."""
    title = " · ".join(filter(None, (terminal.named(), job)))
    if not back:
        return waited(work, title, body, doing=doing, back=False, after=after)
    with _uninterruptible(), terminal.esc_wait():
        return waited(work, title, doing=doing, after=after, handoff=True)


def _saving(work, doing):
    """What `work`, a save made on a page that stays up, answers: waited on as `doing`
    (_wait_job), drawn the moment it is past motion.WAIT, and before that no wait at all,
    nothing drawn and no key typed meanwhile let go, so a key typed after a mark acts on the
    page as it always has.  A wait drawn leaves the page standing, `doing` in its key line's
    place, and hands it back as the press found it (terminal.put_back): what the press changed
    flashes there as after a save had at once."""
    with terminal.put_back():
        page, fetch = terminal.page_up(), Fetch(work)
        fetch.join(motion.WAIT)
        return _wait_job(fetch, "saving", doing, after=0, body=page) if (
            fetch.is_alive()) else fetch.answer()


def apply_held(cfg, seat, held, ask, providers=None):
    """What a seat's page holds (held_over) applied once, then held no more, `seat` (name, record):
    the effort of the orchestrator its record names now as one move, asked first where that
    restarts it by `ask` (seat_effort), every other written at once (efforts_saved), waited on
    with `waited` (`saving <seat>'s efforts`, `back=False`, drawing nothing if answered within
    `motion.WAIT`) as `switch_waited` waits."""
    name, record = seat
    steps = _held_steps(cfg, held) if name else []
    if name is None:    # a seat not made yet takes what its page draws (born_models)
        record.update(held_over(cfg, record, held))
    elif steps:         # a model another window picked since keeps its pick: no effort moves it
        seat_read(cfg, name, record)
    lead = [step for step in steps if step[:2] == (record["orchestrator"], "effort")]
    rest = [step for step in steps if step not in lead]
    said = [_wait_job(lambda: efforts_saved(cfg, name, record, rest),
                      "saving", f"saving {name}'s efforts", after=motion.WAIT)] if rest else []
    for model, _, effort in lead:
        said.append(seat_effort(cfg, name, record, model, effort, ask, providers=providers))
    held.clear()
    return "\n".join(filter(None, said))


def restart_asked(cfg, name, model, ask, effort=None):
    """What a seat's orchestrator move asks before restarting it: `ask` on the card."""
    return ask and (lambda kept: ask(
        (RESTART_ASK if effort else MOVE_ASK).format(
            name, config.model_name(cfg, model), effort),
        MOVE_MEANS[kept], "Restart"))


def switch_waited(cfg, name, model, providers=None, ask=None, effort=None, stepped=False):
    """`orch.switch_orchestrator` run off the drawing thread so its card (`restart_asked`) and
    its waits (`waited`) all stay on the drawing thread: hides the two-thread handoff so one
    switch runs as before, and the card is answered False if anything ends it without an answer
    so the worker never hangs.  From the press until the card is asked or the move ends it is
    waited on as `switching <seat> to <model>`, its model and effort as the seat's row says
    them (config.model_at), and once `Restart` is picked as `restarting <seat> on <model>`: no
    key leaves either, a move under way being past calling off."""
    card = restart_asked(cfg, name, model, ask, effort)
    ready, answered = threading.Event(), threading.Event()
    asked, reply, started, done = [], [False], [], []

    def bridge(kept):
        asked.append(kept)
        ready.set()
        answered.wait()
        return reply[0]

    def run():
        started.append(True)
        try:
            return orch.switch_orchestrator(cfg, name, model, providers=providers,
                                            asked=card and bridge, effort=effort,
                                            stepped=stepped)
        finally:
            done.append(True)
            ready.set()

    def wait(work, job, where):
        return _wait_job(work, job, f"{job} {name} {where}")

    shown = (config.model_said(cfg, model, effort) if effort is not None
             else config.model_at(cfg, selection_of(cfg, name), model, "orchestrator"))
    fetch = None
    try:
        fetch = Fetch(run)
        wait(ready.wait, "switching", f"to {shown}")
        if not asked:
            return fetch.answer()
        if not card(asked[0]):
            answered.set()
            return fetch.answer()
        fetch.began = motion.moment()
        with _uninterruptible():
            reply[0] = True
            answered.set()
            return wait(fetch, "restarting", f"on {config.model_name(cfg, model)}")
    except BaseException:
        answered.set()
        with _uninterruptible():
            if fetch is not None:
                fetch.join()
            elif started:
                while not done:
                    time.sleep(0.001)
        raise


def seat_effort(cfg, name, selected, model, effort, ask, providers=None):
    """Seat `name` moved to `model` with its orchestrator at `effort`, or at the one it runs
    `model` at for None, a restart once `Restart` is picked on the card `ask` asks on
    (asking), the owner's 24 Oct words about the orchestrator: "it should ask me to
    confirm. As this restarts the session."  The move alone writes the record
    (orch.switch_orchestrator), and `selected` then holds it as it is.  What to say under the
    rows, or ""; None where Restart was not picked."""
    note = switch_waited(cfg, name, model, providers=providers, ask=ask, effort=effort,
                         stepped=True)
    try:
        selected.update(config.load_session(cfg, name, required=False) or {})
    except (config.Error, OSError) as exc:
        return note or f"session: {exc}"
    return note


def _set_effort(entry, key, effort, hold=()):
    """`entry`'s `key` at `effort`, None being its own effort, a role's key that lands on the
    effort unset again (_follows); each key of `hold` that follows the effort keeps the one it
    followed, read off `entry` as it stands."""
    if "effort" in entry:
        entry.update(config.held_efforts(entry, hold))
    entry[key] = entry["effort"] if effort is None else effort
    _follows(entry, [key, *hold])


def _follows(entry, keys):
    """Each of `keys`, a role's effort key (config.ROLE_EFFORTS), that sits on the effort
    itself, or on no word (a catalog's `""`), is unset: `same`, it follows the effort again."""
    for key in keys:
        if key != "effort" and entry.get(key) in ("", entry.get("effort")):
            del entry[key]


def _nearest(effort, levels):
    """`effort` where `levels` hold it, else the one of them nearest it in EFFORT_RANK, the
    weaker of two as near; the first of them for a word the ranking does not know."""
    if effort in levels:
        return effort
    if effort not in EFFORT_RANK:
        return levels[0]
    return min(levels, key=lambda word: abs(EFFORT_RANK.index(word) - EFFORT_RANK.index(effort))
               if word in EFFORT_RANK else len(EFFORT_RANK))


def newer_releases(cfg, harness, listed=None):
    """Offered model ids on `harness` with a newer release in `listed`, else in what its logins
    last listed (config.catalog_held after a read), as `releases.newer` gives them."""
    if listed is None:
        listed = config.catalog_held(harness, cfg, after_read=True)
    if not listed:
        return {}
    return releases.newer(listed, {model: config.model_name(cfg, name)
                                   for name in config.offered(cfg)
                                   if (entry := cfg["models"][name])["harness"] == harness
                                   and (model := config.model_id(entry))})


def marked_releases(cfg, harness, listed=None):
    """Marked model ids on this harness with a newer release in its listing (newer_releases)."""
    newer = newer_releases(cfg, harness, listed)
    if not newer:
        return {}
    marked = config.marked_models(cfg)
    return {model: newer[model] for name in config.offered(cfg)
            if name in marked and (entry := cfg["models"][name])["harness"] == harness
            and (model := config.model_id(entry)) in newer}


def _superseded_note(cfg, model):
    """What a press adding a mark to `model` says where it has a newer release (newer_releases),
    asking no harness: "" where it has none.  It says why nothing was marked and not what to do:
    that turns on whether Models has the newer one and what is marked there by then.

    The owner, 24 Nov 2026, of a release and the one before it: "only ever 5.5 should be chosen
    and available."  Asked on 11 Dec 2026 about a model already in use when a newer one comes
    out, the owner: "Tell me, I switch", so a mark that stands keeps standing and running: only
    a press adding one asks here (flip_mark, continue_mark).
    """
    entry = cfg["models"][model]
    release = newer_releases(cfg, entry["harness"]).get(config.model_id(entry))
    return f"{release[1]} is out: no new mark here" if release else ""


def release_notice(cfg):
    """The first marked model with a newer release. Each catalog read already persists its
    answer, so a draw can use the same listing without a separate tick or another harness call."""
    names = config.offered(cfg) if cfg.get("models") else ()
    for harness in dict.fromkeys(cfg["models"][name]["harness"] for name in names):
        newer = marked_releases(cfg, harness)
        if newer:
            old, new = next(iter(newer.values()))
            return f"{old}  newer: {new}  c then Models"
    return ""


def _newest_models(listed, provider=None, keep=(), extras=None):
    """The newest release of each line (`releases.newest`) across `listed`, narrowed to
    `provider` where given (`<provider>/<model>` and any bare id), keeping any id in `keep` or
    `extras` (`{id: label}`) marked `older=True` where `releases.newest` would not offer it."""
    known = extras or {}
    kept = set(keep) | known.keys()
    listed_ids = {model["id"] for model in listed}
    unlisted = [{"id": model, "label": label}
                for model, label in known.items() if model not in listed_ids]
    newest = {model["id"] for model in releases.newest(listed, extras=unlisted)}
    return [dict(model, **({} if model["id"] in newest else {"older": True}))
            for model in listed
            if (provider is None or model["id"].partition("/")[0] in (provider, model["id"]))
            and (model["id"] in newest or model["id"] in kept)] + [
        dict(model, **({} if model["id"] in newest else {"older": True}))
        for model in unlisted]


def _offered(harness, *screen, provider=None, cfg=None, keep=(), extras=None, seen=None, listed=None):
    """The newest release of each line (`_newest_models`) that harness's catalog lists for
    `provider`, its logins `cfg`'s subscriptions' there, asked while `screen` waits on it
    (`waited`), each with the efforts it is offered at (config.efforts), read off that listing
    without asking the catalog a second time.  A `<provider>/<model>` id is that provider's,
    and any other id is shared.  Where `seen` is a list, the raw catalog entries are appended so
    callers can tell an empty catalog from one whose models were all filtered out."""
    if listed is None:
        listed = waited(lambda: config.catalog(harness, cfg), *screen,
                        doing=f"reading the models {harness} offers")
    if seen is not None:
        seen.extend(listed)
    listed_ids = {model["id"] for model in listed}
    return [dict(model, efforts=config.efforts(harness, model["id"], lambda _harness: listed))
            if model["id"] in listed_ids else model
            for model in _newest_models(listed, provider=provider, keep=keep, extras=extras)]


def config_meters(cfg, at=None, moves=None):
    """The lines over the `c` screen's page, on every page, and where its meters are on them
    (meter_spots): each subscription's meter as the main screen draws it (`usage_lines`),
    and under them a line that, while a meter is `at`, the row with the
    highlight, says what its cell has no room for (`usage_detail`), its meter lit as the pointer
    lights it there; none without a grid.  Each meter is one of `moves` where given, gliding to
    a new reading (`meter_moves`), the lines counted back from the page's first (matrix_key)."""
    # one reading of the wall clock, so the meters at rest and each frame are of these cells
    now = time.time()
    rows, width = grid_rows(cfg, now), terminal.layout_width()
    at = metered(at[1], rows) if at and at[0] == "usage" else None
    ending, cells = login_notes(rows, now), usage_cells(cfg, now, rows)

    def drawn(cells):
        return usage_lines(cfg, width, lit=at, rows=rows, ending=ending, cells=cells)
    meters = drawn(cells)
    if not meters:
        return [], {}
    detail = "  " + usage_detail(cfg, at, width, now, rows, ending) if at else ""
    spots, first = meter_spots(width, rows, 0), -1 - len(meters)
    if moves is not None:
        moves += meter_moves(rows, cells, [first + line for line, (_, on) in spots.items()
                                           for _ in on],
                             lambda cells: dict(enumerate(drawn(cells), first)))
    return [*meters, detail], spots


def meters_led(meters, body, places, under, keys, moves=()):
    """The lines over the `c` screen's page and their places, its `body`, `places` and `moves`,
    as it draws them with `under` under the page: the meters (config_meters: their lines and
    places) over the page while they leave it page_least, else its first lines, which scroll
    with it, so a short screen keeps its room for what is under the page."""
    over, spots = meters
    if page_room(under, keys, over) >= page_least(body, places):
        return over, spots, body, places, list(moves)
    return [], {}, [*over, *body], {**spots, **{line + len(over): place for line, place
                                                in places.items()}}, [
        (line + len(over), *rest) for line, *rest in moves]


def page_room(under, keys, over=(), lead=None):
    """The lines a matrix screen has for its rows between `over` and `under`, lines of its own
    above and below them, and its key line: under 1 where those leave none."""
    return terminal.height() - 5 - len(terminal.key_line(keys, first=lead)) - len(under) - len(over)


LISTS = ("effort", "listed", "login")    # what a row of a list open over the models table is


def page_least(body, places):
    """The lines a page of `body` needs to show any row of it whole between page_said's two, a
    list's under what it hangs from; 0 where no models table is on it.  On fewer the page is a
    short one: its last line is the counts' alone, and a row taller than the rest of it keeps its
    first line at the top (page_shown)."""
    lines = Counter(row for line in places for row in rows_on(places, line))
    listed = any(row[0] in ("model", *LISTS) for row in lines)     # a list may cover every model
    return min(len(body), 2 + max(*lines.values(), len(drop_list.hung(body)) + 1)) if listed else 0


def matrix_page(body, places, here, top, under, keys, over=(), lead=None, keyed=None):
    """The page of a matrix screen's rows that fits between `over` and `under` (page_room): (top,
    room), the first line of `body` shown and how many are, a short page's counts (page_least)
    under them, which a line page_room leaves spare holds; one of a single line has them on the
    rule over it (page_rule), as a line more would scroll the screen from under what a click is
    read on.  `top` stays where it was while the page holds every line of `here`, or for a row
    taller than the page its `keyed`th line (from 0), or with none any of its lines, clear of
    page_said where the page has room for both, as it has for a list's row, else moves the least
    that makes it so, never past the last page; where page_said covers the page, the pointer
    lighting a row on it, or leaving rows, never turns it."""
    room = page_room(under, keys, over, lead)
    short = room < page_least(body, places)
    room = max(2, room - 1) if short and room > 1 else max(1, room)
    # A page too short for every row follows `here` rather than keep its top, which a review of
    # 7 Nov 2026 asked for: on 40×12 no layout of the models screen shows every role's line, so
    # a page kept at its top would hide the role the highlight moves to.
    drawn = [line for line in places if here in rows_on(places, line)] or [0]
    if (terminal.as_drawn() and 0 <= top <= max(0, len(body) - room)
            and (terminal.off_rows() or (ptr := terminal.pointer())
                 and terminal.pointer_spot().what == here and not terminal.away()
                 and 0 <= (at := ptr.row - 3 - len(over)) < room and top + at in drawn)
            and page_said(body, places, top, room)):
        return top, room
    lo, hi = drawn[-1] - room + 1, drawn[0]       # the tops holding every line of the row
    if lo > hi:                                   # taller than the page: keep line `keyed` shown
        want = keyed if isinstance(keyed, (tuple, list)) else (keyed,)
        held = [drawn[i] for i in want if i is not None and 0 <= i < len(drawn)] or drawn
        # a short page's top line is the row's first once that is past, never the one kept shown
        lo, hi = held[0] - room + 1, max(drawn[0], held[-1] - 1) if short and room > 1 else held[-1]
    tops = range(max(0, lo), min(hi, max(0, len(body) - room)) + 1)
    clear = [at for at in tops if not short or drop_list.hung(body)
             if page_said(body, places, at, room).keys().isdisjoint(line - at for line in drawn)]
    return min(clear or tops, key=lambda at: abs(at - top)), room


def rows_on(places, line):
    """The rows on `line` of a page: its own, and each cell's that is one (terminal.under), but
    the one beside a list open (drop_list.BESIDE)."""
    row, cells = places.get(line) or (None, ())
    return {row, *(cell[3] for cell in cells if len(cell) > 3)} - {None, drop_list.BESIDE}


class Heads(str):
    """The models table's column names, which stay over its rows (page_said)."""


def page_said(body, places, top, room):
    """What covers lines of the `room` from `top` where the models table is on a page too short for
    `body`, by its line there: on the first the column names (Heads) while a model, or a list
    over it, shows under them and how many rows have a line out of view above, on the last how
    many below, `↓ 4 more`, both counts under the last on a short page (page_least) and an open
    list's own where it is cut, what that hangs from over it (drop_list.Over), and nothing on the
    lines left of a row whose name is out of view."""
    if not (least := page_least(body, places)):
        return {}
    short, last, end = room < least, top + room - 1, len(body)

    def rows(first, end, listed=False):
        return {row for line in range(first, end) for row in rows_on(places, line)
                if (row[0] in LISTS) == listed}
    hung = drop_list.hung(body)
    owner = {places[line][0] for line in hung}      # its name always shows, so it is never hidden
    names = next((terminal.ANSI.sub("", line) for line in body[:top + 1]
                  if isinstance(line, Heads) and not short
                  and any(row[0] in ("model", *LISTS) for at in range(top + 1, end)
                          for row in rows_on(places, at))), "")
    lead = bool(names or not short and rows(0, top))    # whether the first line is theirs
    kept = [line for at, line in enumerate(hung[:room - 1])      # a line left for the lit row
            if line < top + lead + at]

    def hidden(listed):
        above = rows(0, top + lead + len(kept), listed) - owner
        below = rows(last + 1, end, listed) - owner
        # and what the count itself covers: a list's last row too, as the list's side is under it
        if (below or listed) and not short:
            below |= rows(last, end, listed) - owner
        # a list open, no row of the page is lit, so one out of view both ways is hidden, once
        return above, below - above if hung else below
    above, below = counted = hidden(False)
    if any(own := hidden(True)):
        counted = own       # the keys move in the list alone, so what it hides is what they reach
    up, down = (f"  {arrow} {len(gone)} more" if gone else ""
                for arrow, gone in zip("↑↓" if terminal.utf8() else "^v", counted))
    said = {line - top: "" for line in range(top, last + short)
            if places.get(line, (None,))[0] in above}
    if short:
        said[room] = up + down
    else:
        said.update({0: up + names[len(up):]} if lead else {})
        said.update({room - 1: down} if down else {})
    return {**{at: terminal.styled(line, "dim") for at, line in said.items()},
            **{at: body[line] for at, line in enumerate(kept, lead)}}


def page_shown(body, places, here, top, room, over=0):
    """The lines of a matrix screen's page, `room` from `top` and a short one's counts, and their
    places (page_places), what page_said has for them over all but the lines of `here`, whose
    first line leads a short page turned past it."""
    shown, spots = body[top:top + room], page_places(places, top, room, over)
    for at, line in page_said(body, places, top, room).items():
        if room == 1:       # its line whole, its name and the counts on the rule (page_rule)
            break
        if at == room:
            shown.append(line)
        elif at < len(shown) and here not in rows_on(places, top + at):
            shown[at] = line
            spots.pop(over + at, None)
        elif at == 0:
            first = min(line for line in places if here in rows_on(places, line))
            shown[0], spots[over] = body[first], page_places(places, first, 1, over)[over]
    return shown, spots


def page_rule(body, places, top, room):
    """What the rule over a short page of one line says (terminal.rule_line): the name of the row
    that line is of, or its list hangs from, where it is out of view, and the counts (page_said);
    "" over any other."""
    if room > 1 or not (counts := page_said(body, places, top, room).get(room)):
        return ""
    counts, on = terminal.ANSI.sub("", counts).strip(), rows_on(places, top)
    first = min(drop_list.hung(body) or (
        line for line in places if on & rows_on(places, line)), default=top)
    name = terminal.plain(body[first]).lstrip("›> ") if first < top else ""
    return "  ".join(filter(None, (
        terminal.cut(name, terminal.layout_width() - 6 - terminal.cells(counts)), counts)))


def page_places(places, top, room, over=0):
    """A matrix screen's `places` on the `room` lines of its page from `top`, `over` lines above
    them, as terminal.frame takes them: each with which of its row's lines it is, counted from
    the row's first though the page starts past it, so a row taller than its page is known
    line by line wherever it is turned to (terminal.held).  A line of a row whose cells are on
    its others -- a model's name folded over its marks -- is on nothing, though they be off the
    page: a cell of the row over no column, so it is no band (terminal.under) and still the
    row's, the pointer's light going out as it comes under a still pointer (terminal.lit)."""
    celled = {row for row, cells in places.values()
              if cells or isinstance(row, tuple) and row[:1] == ("model",)}
    first = {places[line][0]: line for line in sorted(places, reverse=True)}
    return {over + line - top: (row, cells if cells or row not in celled else [(1, 0, None)],
                                0 if row is None else line - first[row])
            for line, (row, cells) in places.items() if top <= line < top + room}


def note_lines(note):
    """A matrix screen's `note`, dim lines of its own under a blank one; none for no note."""
    return ["", *(terminal.styled("  " + part, "dim") for line in note.splitlines()
                  for part in terminal.wrap(line, terminal.layout_width() - 2))] if note else []


def matrix_key(title, body, places, rows, here, top, note, keys, timeout=None, marks=2,
               began=None, going=None, clock=None, moves=(), under=(), over=(),
               over_places=None, lead=None, keyed=None, placed=None, doing="",
               room_keys=None, flash=None, wake=None, ticks=False, decorate=None, beside=None):
    """One draw of a matrix screen and the key read on it: (act, here, column, top).

    The `c` screen and a project's feature switches are read this way: rows the highlight moves
    through, and on a row cells, one a column.  `places` is {line: (row, cells)}, each cell
    (first, last, column) counted from 1 as the terminal counts.  On a screen too short for
    every row the part the highlight is on is shown, `over` has lines of its own above it and
    `under`, then `note`, under it, whatever the height; `moves` counts `under`'s on after
    `body`'s, and `over_places` are `over`'s, each cell on a line a row of its own (a meter on
    `c`).  ↑/↓, k/j and the wheel move `here` through `rows`, turning the pages of a row
    taller than the page, as far as its line `keyed` stays shown (matrix_page), before
    they leave it, and ←/→ along those that share a line (terminal.moved).  A click on a row
    makes it `here`, and one on a cell makes that the column, acting `space` on the first
    `marks` columns and `click` on another's; `column` is None where
    no cell was clicked; a cell that only explains is none.  The pointer does the same and acts
    on nothing, the cell it is on lit.  `act` is `back` for Esc or a click on `esc back`, None when the screen wants drawing again -- a
    resize, the pointer, a click with no act, `wake` with something to read (`_HubWake.fd`), or
    `timeout` seconds with no key, `tick` for the last where `ticks` -- a character key's character, its
    key-line item's too (`a apply to current sessions`), and any other key's name, `enter` a click
    on `⏎`'s and `space` one on `␣`'s, `left` and `right` one on an arrow of `lead`, a page mark,
    or on a cell that is `left` or `right`.
    `began` says since when what `body` was read from was being fetched, or None, looked at
    before reading it, so one landing since is never missed; while `going()`, the rule under the
    header glides (`motion.fetching`), `doing`, given with `began`, says last what it waits on
    as `waited` does, where the screen holds it and every line of `body`, and the read ends,
    None, once it lands.  `going` without `began` ends the read so too, nothing gliding.
    `clock` moves what `moves` -- (line, key, value, start) -- says is news (`motion.Clock.look`)
    on the lines shown, `over`'s counted back from the page's first, -1 its last, each by `start(clock, row, since, before)`, its frames drawn while the
    key is waited for; a key or acting click, not the pointer, ends them on their last frames.  When `placed` is
    given, it holds the screen's spots from that draw.  `flash`, (row, *cells), blinks (`blink`,
    `held_cells`), the read then ending None so it is drawn again.  `decorate` may change the
    displayed text given the lines and their places once the page is known.  A click on nothing
    else is Enter on `beside`, where given.
    """
    # the key line the room is sized by, one a hover does not change, so hover never scrolls
    # rows; the drawn one longer by more than the line page_room leaves spare sizes it, as the
    # frame would pass the terminal's last line and scroll from under what a click is read on
    sized = (room_keys if room_keys and len(terminal.key_line(keys, first=lead))
             <= len(terminal.key_line(room_keys, first=lead)) + 1 else keys)
    said = note_lines(note)
    waits = spinner_lines(doing, began, len(over) + len(body) + len(under) + len(said),
                          len(terminal.key_line(sized, first=lead)))
    said = [*said, *waits]
    below = [*under, *said]
    top, room = matrix_page(body, places, here, top, below, sized, over, lead, keyed)
    shown, visible = page_shown(body, places, here, top, room, len(over))
    if (came := terminal.came(here, visible)) is not None:
        return None, here, came, top      # its word under the pointer lit with the row
    first = 3 + len(over)     # the screen row of the page's first
    if began is not None and clock is None:
        clock = motion.Clock()
    lines = [*over, *shown, *under, *said]
    if decorate:
        decorate(lines, visible)
    spots = terminal.frame(title, lines, keys, first=lead, said=page_rule(body, places, top, room),
        places={**(over_places or {}), **visible},
        drawn=clock and (lambda: clock.drawn(moves, lambda line: first + line if line < 0
                                             else first + len(shown) + line - len(body)
                                             if line >= len(body) else first + line - top
                                             if top <= line < top + len(shown)
                                             and shown[line - top] == body[line] else None,
                                             began=began)))
    if placed is not None:
        placed.clear()
        placed.update(spots or ())
    if flash is not None:
        blink(held_cells(places, *flash))
        return None, here, None, top
    if waits:                 # the last line drawn
        clock.start([(first + len(shown) + len(below) - 1, 3)], motion.spinning(began))
    terminal.asked_again()    # a draw asked for before the one just made is answered
    waited = time.monotonic()
    if clock is None or clock.wait() is None and began is going is None:    # nothing moves or lands
        key = terminal.read_key(timeout) if wake is None else terminal.read_key(timeout, wake)
    elif wake is None:
        key = moving(clock, timeout=timeout or TICK, going=going)
    else:
        key = moving(clock, wake=wake, timeout=timeout or TICK, going=going)
    if key is None:           # a tick: the wait ran out, no word nor draw asked ending it first,
        tick = (ticks and timeout is not None and time.monotonic() - waited >= timeout
                and terminal.as_drawn() and not terminal.asked_again())  # a resize `moving` took
        return "tick" if tick else None, here, None, top
    act, column = key.char if key.name == "char" else key.name, None
    if act in ("click", "point"):
        spot = terminal.under(key, spots)
        if spot.what is not None:
            here, column = spot.what, None if isinstance(spot.cell, tuple) else spot.cell
        if act == "point":
            return None, here, column, top
        if spot.what is None:         # a key-line item does what its key does
            item = {"esc": "back", "⏎": "enter", "␣": "space", "←": "left", "<": "left",
                    "→": "right", ">": "right"}.get(spot.cell, spot.cell or "")
            act = (item if item in ("back", "enter", "space", "left", "right")
                   or len(item) == 1 and item.isalpha()
                   else None)
            here, act = (beside, "enter") if act is None and beside else (here, act)
        else:
            act = "enter" if here[0] in ("row", "usage", "harness") else None   # runs its step
            if column in ("left", "right"):
                act = column          # an arrow drawn on a row (config_page's step)
            elif column is not None:
                act = "space" if column < marks else "click"
    if clock is not None and act is not None:
        clock.settle()                # a key ends what moves on its last frame
    if act in ("esc", "eof"):
        return "back", here, column, top
    step, drawn = terminal.step(key), [*(over_places or {}).values(), *places.values()]
    if step and rows:
        mine = [line for line, (row, _) in places.items() if row == here]
        # a short page's top line is not its own once turned past the row's first (page_shown)
        turn = room - (1 < room < page_least(body, places))
        turned = matrix_page(body, places, here, top + step * turn, below, sized, over, lead,
                             keyed)[0]
        if mine and (mine[-1] >= top + room if step > 0 else mine[0] < top) and turned != top:
            top = turned          # a row taller than the page: its next page before the next row
        else:
            here = terminal.moved(here, rows, drawn, step)
    elif act in ("left", "right") and here in rows:
        here = terminal.moved(here, rows, drawn, along=1 if act == "right" else -1)
    return act, here, column, top


@terminal.clicks_its_own
def config_matrix(cfg, keyboard, session=None, selected=None, providers=None, born=False):
    """The `c` screen read with the keys until Esc; the config as it left it, each
    subscription's meter over its page (config_meters).  Seat `session`'s is its matrix alone,
    no row under it, no `a` and no build.  `born`, it is a new session's models
    screen instead (born_models): `selected` is the born row's own, each mark and effort changed
    there alone, for a seat not made yet; no row under the models and no `a`; Enter on a
    mark or an effort starts the session, true, and Esc goes back to the row, false.

    `cfg` follows config.toml, whoever saves it (configured), and `selected` `session`'s record
    over it, both read again before each draw -- every second while waiting for a key -- on this
    thread so a read cannot land over a save; the highlight and column stay where they are while
    their row is; each draw follows the terminal's background as the ak screen's does
    (terminal.follow).  The born row's screen keeps the row's config, its seat's to be made of,
    and the shades it opened in, as every page but the ak screen and `c` does.  A
    key whose save is refused over a file changed since (_saved) brings the owner back here from
    the page it was on, and says so under the rows (CHANGED); a page that cannot read the file,
    `Machines` reading it itself, brings them back saying why.
    Its role marks are that seat's models: Space or a
    click flips one (flip_mark), the orchestrator moving the seat once asked, the roles saved
    to the record for the runs it launches next, a press that moved what the cell shows with
    nothing said and no card or wait drawn blinking its cell (`blink`), the mark filling or
    emptying over two frames and one refused shaking (motion.toggled); `w` on a model's row
    marks or unmarks what its role continues with (continue_mark).  With no `session` the marks
    are new seats', [defaults], what the next `n` starts from (defaults_mark), no open seat
    changing till Enter on `a` gives them to the seats ticked under the models (apply_defaults).
    ↑/↓, k/j and the wheel move between rows, the keys line by line where each role has one
    (_role_lined), and ←/→ between each mark and the effort beside a marked one, on that line
    alone there (config_columns).  Space on an effort steps that role's alone up,
    from its highest round to its lowest: each
    change is saved where it is new seats' (config_effort), a seat's page holding it till it
    closes or a model is picked on it, which apply it first (apply_held), and drawn at
    once. A step onto the model's highest sends a light through its word (config_body). Nothing
    replays after another screen.
    Enter on a marked model's mark or effort drops that role's efforts open there, over the rows
    under it (effort_row.listed, drop_list.laid), as does a click on the effort's words, and
    Space where several are ticked; not the orchestrator's of one seat, which runs at one effort,
    and not by Enter on `born`'s screen.  ↑/↓ move in it, and Space or a click ticks or unticks
    one effort, saved at once, the last one taking the model out of the role (tick_effort).
    Enter, Esc, a click beside it, which does nothing else, or its model unmarked closes it.
    A harness on `c` drops its models open the same way (model_lists).
    A model's label takes no click: only its marks and efforts do.  Enter or a
    click on `Models` opens its page (models_page), on `Subscriptions` its page
    (config_subscriptions), on `Limits` its page (config_limits), and on `Your runs` the
    tables of your own runs (your_runs_screen).
    ↑ past the first model, and the pointer, reach, and ←/→ go along,
    the meters over the page: one is lit as the main screen lights it, and Enter or a click
    opens its row on `Subscriptions` (config_subscriptions); `Notifications` opens
    notifications_page.show.  agentkit's build is read under `c`'s rows, dim, where a page has
    room for it: `Version` alone until git, asked once a visit off the drawing thread, has answered.
    On a screen too short for every row the part the highlight is on is shown under the column
    names, the rows out of view counted (page_said), and what the last key could not do -- a pair that cannot run, a switch, a save or a failed catalog -- has
    lines of its own under it, whatever the height, until the next key.  The worker token's date
    stands under the rows from TOKEN_WARN_DAYS out.
    """
    global _held, _stood, _presses
    outer = _held, _stood, _presses
    _stood, _presses = {}, None
    if not born:
        _held = cfg, NOT_READ
    try:
        with _HubWake() as hub:
            return _config_matrix(cfg, keyboard, session, selected or {}, providers, born, hub)
    finally:
        _held, _stood, _presses = outer


def _config_matrix(cfg, keyboard, session, selected, providers, born, hub, sheet=None):
    """config_matrix's screen, drawn again on `hub`'s word and each STIR, a new seat's too:
    a meter that comes back shows without a key.  With `sheet` it is Apply's (apply_defaults):
    `selected` is its draft of new seats' roles, which no press takes further, and its panel
    stands under the models."""
    global _stood, _presses
    from . import watch   # here, not at the top: the menu draws without the tick
    standing = watch.token_standing() or ""     # a file's date, read once a visit
    title, under = ("new session", ()) if born else ("config", ()) if sheet else config_face(session)
    seat = (session, selected) if session or born else None     # whose efforts a step changes
    pool = not seat                                             # new seats' page: any number of orchs
    build = None if seat or sheet else Fetch(update.agentkit_version)     # `c`'s own last line
    note, held = "", {}     # what the last key said; what it holds till it closes (held_over)
    here, column, top = sheet and sheet.here, 0, 0
    clock = sheet and sheet.clock or motion.Clock(page=True)
    save = sheet.save if sheet else (lambda changed: selected.update(changed) or "") if born else (
        lambda changed: defaults_saved(cfg, selected, changed))
    opened = None     # the model whose efforts are dropped open, and the column that opened them
    dropped = got = asked = spot = lists = None    # open harness, catalog, refresh, lit index, lists
    presses = _Presses()
    if under:
        _presses = presses
    refused = {}      # what the last `a` said (apply_defaults), fitted under the rows each draw
    while True:
        if not born and terminal.follow(ask=True):   # its terminal's new shades, as the ak screen
            clock.forget()
        # a file that will not load is tried each pass (holding); the config held, as a page
        # opened here may have read it again (_reread)
        if not born:
            previous, cfg = cfg, holding(_held[0])
            if under:
                presses.read(cfg)
            if under and (lists is None or cfg is not previous):
                lists = model_lists(cfg, keyboard)    # both screens restore what either took out
        if sheet:
            here = sheet.follow(cfg, here)
        elif not born:
            marks_read(cfg, session, selected)
        # the meter the highlight or the pointer is on, lit as the main screen lights one
        moves = []
        over, meters = config_meters(cfg, None if terminal.away() else here, moves)
        names = config_models(cfg)
        was = list(_stood)
        if under:
            _stood = lists[2](_stood)
        if dropped and dropped not in _stood:    # its login gone, by another screen: it closes,
            next_head = list(_stood)[min(was.index(dropped), len(_stood) - 1)] if _stood else None
            here, dropped = ("harness", next_head), None        # the light on the name there
        models = [*(("model", name) for name in names),
                  *(("row", row) for row in under)]
        rows = [cell[3] for _, cells in meters.values() for cell in cells] + models
        if under:       # on `c` each harness over its models
            rows[-len(models):] = [*(row for harness in _stood for row in (("harness", harness), *(
                ("model", name) for name in names if cfg["models"][name]["harness"] == harness))),
                *models[len(names):]]
        shows = {name: config_columns(cfg, selected, name, pool=pool) for name in names}
        as_drawn = held_over(cfg, selected, held)
        ticked = ticked_efforts(cfg, as_drawn, *opened) if opened else []
        if opened and not ticked:       # its model unmarked since, here or by another screen:
            here, column, opened = ("model", opened[0]), opened[1] % 3, None   # onto the mark
        listed = opened and effort_row.listed(
            effort_levels(cfg["models"][opened[0]], cfg), ticked,
            dict(sheet.kept if sheet else ()).get((opened[0], opened[1] % 3), ()))
        if dropped and asked is None:       # asked again, behind what it last listed
            asked = Fetch(lambda harness=dropped: (config.catalog(harness, cfg), (
                config.listed_providers(harness) if harness in config.provider_hosts() else None)))
        if dropped and asked and not asked.is_alive():
            if "answer" in asked.got:
                got, asked = asked.got["answer"], False
            elif isinstance(asked.got["error"], config.Error):      # why, while its list is open
                note = note or f"config: {asked.got['error']}"
        if dropped:
            listed, press = lists[1](dropped, got)
            listed = listed or [(("listed", None), "", (
                "none listed" if asked is False else
                "not read" if asked and not asked.is_alive() else "reading its models"), 0)]
        terminal.keep_lit(listed)       # what it has lit is what the next key acts on
        if listed:      # its rows alone are the keys' while it is open
            rows = [row for row, *_ in listed]
            if here not in rows:        # as it opens the first on; that line gone, the one there
                here = rows[min(spot, len(rows) - 1)] if spot is not None else next((
                    row for row, *_, on in listed if (row[1] in ticked if opened else on)), rows[0])
        spot = rows.index(here) if listed else None
        # the highlight is the row itself; Apply's panel knows its own (lay)
        here = here if here in rows or sheet and here[0] not in GRID else models[0]
        columns = shows[here[1]] if here[0] == "model" else ()
        if here[0] == "model" and column not in columns:      # no effort or review here: step left
            mark = column - 3 if column >= 3 else column
            column = (mark if mark in columns else
                      max((col for col in columns if col < mark), default=columns[0]))
        on_model = here[0] == "model"
        acts = on_model and cell_acts(cfg, as_drawn, selected, here[1], column, pool=pool)
        opens = lambda row: row[0] in ("row", "usage") and row != SAFETY_PAUSE     # else in place
        continues = not born and on_model and cell_acts(cfg, as_drawn, selected, here[1], column, "w", pool=pool)

        def listing():
            """The efforts ticked in the cell at hand, where it has a list to open: a seat's
            orchestrator has none, as it runs at one effort."""
            at = here[0] == "model" and (pool or column % 3) and (cfg, as_drawn, here[1], column)
            chosen = at and ticked_efforts(*at)
            offered = at and effort_levels(cfg["models"][at[2]], cfg)
            return chosen if at and len({*offered, *chosen}) > 1 else []
        words = listing() if not sheet or column >= 3 else []    # on a mark there Enter applies
        ticks = here == SAFETY_PAUSE or listed and here[1] is not None and (
            dropped or ticked != [here[1]] or cell_acts(
                cfg, as_drawn, selected, opened[0], opened[1] % 3, pool=pool))
        several = column >= 3 and len(words) > 1
        steps = acts and not several

        def make_keys(shown, apply=None):
            if listed:
                space = "log in" if here[0] == "login" else "on or off"
                return terminal.keys("esc back", space=space if ticks else None,
                                     enter="close the list", move=("move",))
            return terminal.keys(
                *[CONTINUE_KEY.format(ROLE_MARKS[not terminal.utf8()][4])] * (continues and shown),
                *([APPLY_KEY] if under else []), "esc back",
                space="mark" if ticks else "efforts" if born and several and shown else
                None if not (steps and shown) else
                "step" if column >= 3 else "main" if continues or not (born or column) else "mark",
                enter="models" if here[0] == "harness" else "open" if opens(here) else
                "start" if born else
                "efforts" if words and shown else apply)

        keys, drawn_room = make_keys(True), terminal.layout_width()
        in_use = {}
        boxes = {}
        body, places = config_body(cfg, None if terminal.away() else here, column,
                                   as_drawn, providers, moves, under, shows=shows,
                                   room=drawn_room, in_use=in_use, boxes=boxes, pool=pool,
                                   kept=sheet.kept if sheet else ())

        def keep_in_use(lines, visible):
            if any(row in in_use and part == in_use[row][0] for row, _, part in visible.values()):
                return
            for index, (row, cells, _) in reversed(visible.items()):
                if row not in in_use:
                    continue
                _, status = in_use[row]
                last = max((end for _, end, *_ in cells), default=0)
                if after := _model_status(lines[index], last, status, drawn_room):
                    lines[index] = after
                    return

        # agentkit's build, read under every page with room for it, and what was said under it
        going = build.is_alive if build and build.is_alive() else None
        said = note or (standing if page_room(note_lines(standing), keys) > 1 else "")
        version_line = ("" if not build or page_room(note_lines(f"Version\n{said}"), keys)
                        < page_least(body, places) else "Version" if going else
                        f"Version {build.answer() or '?'}")
        shown_note = (note.fit(terminal.layout_width() - 2,
                               max(1, page_room(note_lines(version_line) or [""], keys) - 2))
                      if isinstance(note, orch.RoleRefusal) else said)
        told = said_once("\n".join(filter(None, (version_line, shown_note))),
                         refused, page_room((), keys, over) - len(body))
        if sheet:
            if (laid := sheet.lay((over, meters, body, places, moves), here, top, make_keys, note)) is None:
                return cfg
            over, meters, body, places, moves, below, keys, here, top, apply = laid
            rows, told = rows if listed else [*rows, *sheet.targets], ""
        else:
            over, meters, body, places, moves = meters_led((over, meters), body, places,
                                                           note_lines(told), keys, moves)
            below, apply = (), None
        if listed:      # over the rows under its cell, which stay where they are
            before = body
            cell = (("model", opened[0]), *boxes[opened[0], opened[1] % 3]) if opened else (
                ("harness", dropped), 0, 1, min(drawn_room, max(boxes[dropped][2], 5 + max(
                    terminal.cells(text) for _, _, text, _ in listed))))    # no name cut
            body, places = drop_list.laid(body, places, cell, listed, here)
            meters = dict.fromkeys(meters, (drop_list.BESIDE, []))
            # what moves on a line it covers would be drawn over it
            moves = [move for move in moves if move[0] < 0 or body[move[0]] == before[move[0]]]
        keyed, on_page, room_keys = _model_keyed(places, here, column), True, None
        first = top
        if on_model:
            first, room = matrix_page(body, places, here, top, [*below, *note_lines(told)], keys,
                                      over, keyed=keyed)
            _, visible = page_shown(body, places, here, first, room)
            if not (on_page := any(row == here and part == (keyed[0] if isinstance(keyed, tuple) else keyed)
                                   for row, _, part in visible.values())):
                keys, room_keys = make_keys(False, apply), keys
        terminal.rows_are({None: here})     # what the key line's keys act on
        was, (act, here, clicked, top) = here, matrix_key(title, body, places, rows, here, top,
                                            told, keys, marks=3, under=below,
                                            timeout=STIR, going=asked.is_alive if dropped and asked
                                            and asked.is_alive() else going,
                                            clock=clock, moves=moves, over=over,
                                            over_places=meters,
                                            keyed=keyed,
                                            room_keys=room_keys,
                                            decorate=keep_in_use if in_use else None,
                                            wake=hub.fd, beside=listed and drop_list.BESIDE)
        column = opened[1] if here[0] == "effort" else column if clicked is None else clicked
        here, column, top = _role_lined(places, shows, was, here, column, act, top, first, on_page)
        if act is None:
            here = was if here == drop_list.BESIDE else here    # the pointer off an open list
            hub.drain()               # the warm server's word, if one woke it, taken
            continue                  # a tick, a resize or the pointer: drawn again
        note, refused = "", {}
        if listed and act != "space":     # Enter, Esc or a click beside it closes it, no more
            if act in ("enter", "back"):
                here, column = (("model", opened[0]), opened[1]) if opened else (
                    ("harness", dropped), column)
                opened = dropped = None
            continue
        if sheet and (at := sheet.press(act, here, top, words and on_page)) is not None:
            here = at
            continue

        def around(card, keys):   # the matrix laid out at this draw's size, the question under it
            over, meters, body, places, _ = meters_led(config_meters(cfg), *config_body(
                cfg, None if terminal.away() else here, column, as_drawn, providers, rows=under,
                shows=shows, pool=pool), card, keys)
            first, room = matrix_page(body, places, here, top, card, keys, over,
                                      keyed=_model_keyed(places, here, column))
            page, spots = page_shown(body, places, here, first, room, len(over))
            shown = [*over, *page]
            return framed(clock, title, [*shown, *card], len(shown), card, keys, {**meters, **spots},
                          page_rule(body, places, first, room))

        def grid(draft, sheet):     # new seats' models over the sessions `a` lists, as `c` has them
            _config_matrix(cfg, keyboard, None, draft, providers, False, hub, sheet)
        ask = asking(clock, around)
        if act == "back" or born and act == "enter" and here[0] != "usage":   # a meter opens
            # closing applies what the page holds; what that could not do keeps it open, said
            if not (note := seat and apply_held(cfg, seat, held, ask, providers)):
                return act == "enter" if born else cfg
            continue
        try:
            if act == "a" and under:
                clock.forget()            # what moved ends as the sessions open
                refused = apply_defaults(cfg, grid, clock, presses.worked, presses.changed())
                continue
            if act == "enter" and opens(here):
                clock.forget()            # another screen: the matrix back from it replays nothing
            if here == ("row", CONFIG_ROWS[0]):
                if act == "enter":
                    models_page(cfg, keyboard, lists)
            elif here[0] == "usage":
                if act == "enter":
                    note = config_subscriptions(cfg, keyboard, here[1])
            elif here == ("row", CONFIG_ROWS[1]):
                if act == "enter":
                    note = config_subscriptions(cfg, keyboard)
            elif here == SAFETY_PAUSE:
                if act in ("space", "enter"):     # Enter too, as a click on the row is
                    before = copy.deepcopy(cfg)
                    cfg["continue_safety_pause"] = not config.continue_safety_pause(cfg)
                    if not (note := _saved(cfg, cfg, before)):
                        blink(held_cells(places, here))
                    # its label back on a page turned to the lines under it: the state it holds
                    top = min(top, min(line for line, (row, _) in places.items() if row == here))
            elif here[0] == "row":
                if act == "enter":
                    if here == AUDIT:
                        config_audit(cfg)
                    elif here == MACHINES:
                        config_machines(cfg)
                    elif here == LIMITS:
                        config_limits(cfg)
                    elif here == YOUR_RUNS:
                        your_runs_screen(cfg)
                    else:
                        notifications_page.show()
            elif here[0] == "harness":
                if act == "enter":      # as it last listed them, until it answers
                    dropped, asked, got = here[1], None, (config.catalog_held(here[1], cfg), None)
            elif dropped and here[1] is None:       # `none listed`: nothing to press
                pass
            elif dropped:       # Space, or a click: in or out, or signed in
                note, asked = press(here), None if here[0] == "login" else asked
                if not note:
                    blink(held_cells(places, here))
            elif here[0] == "effort":         # Space, or a click on it: on or off
                screen = terminal.on_screen()
                note = tick_effort(cfg, session, selected, held, *opened, here[1], providers,
                                   ask, born, save)
                if not note and not isinstance(note, Unchanged) and terminal.on_screen() == screen:
                    blink(held_cells(places, here))
            elif act == "enter" and on_page and words:
                # the first ticked, as drawn
                here, opened = ("effort", None), (here[1], column)
                presses.worked = [list(config.ROLE_EFFORTS)[column % 3]]
            elif act in ("left", "right"):      # along the line it is on
                if boxes[here[1], 0][0]:       # the first role is under the name
                    columns = [col for col in columns if col % 3 == column % 3]
                column = terminal.moved(column, columns, (), 1 if act == "right" else -1)
            elif (can_act := on_page or clicked is not None) and (
                    act == "space" and column < 3 or act == "w" and continues):
                # `w`: the owner, 1 Dec 2026, of the model selectors "in every role": "be an
                # option to say, hey I want the following main models, but if out of usage, then
                # continue with the following model/s".  Shown two designs, they picked their own
                # key with no mode: Space marks main as today, `w` marks continue with.
                screen, mark = terminal.on_screen(), column % 3     # `w` on an effort: its role's
                note = (continue_mark(cfg, session, selected, here[1], mark, providers, save)
                        if act == "w" else
                        flip_mark(cfg, session, selected, held, here[1], mark, providers, ask,
                                  born, save))
                if note != "":      # refused, said or (None) not: the mark shakes
                    clock.touch(("mark", here[1], mark))
                elif not isinstance(note, Unchanged) and terminal.on_screen() == screen:
                    blink(held_cells(places, here, mark))
            elif can_act and act in ("space", "click"):
                role = list(config.ROLE_EFFORTS)[column - 3]
                before = cell_efforts(cfg, as_drawn, here[1], role)
                hold = effort_hold(shows[here[1]], column)
                if (act == "click" or len(before) > 1) and listing():
                    here, opened, presses.worked = ("effort", None), (here[1], column), [role]
                    continue
                page, screen = seat and (selected, held), terminal.on_screen()
                note = config_effort(cfg, here[1], 1, wrap=True, role=role, seat=page, hold=hold,
                                     defaults=None if seat else selected, save=sheet and save)
                if not note and cell_efforts(cfg, held_over(cfg, selected, held), here[1], role) != before:
                    presses.worked = [role]     # roles_shown has no effort of a model continued with
                    if terminal.on_screen() == screen:
                        blink(held_cells(places, here, column))
            if here[0] == "model" and (act in ("left", "right") or (
                    on_page or clicked is not None) and act in ("space", "w", "click")):
                if mine := [line for line, (row, _) in places.items() if row == here]:
                    top = min(top, mine[1 + column % 3 if _model_folded(places, mine) else 0])
        except Changed:     # the page it was made on closed; the next pass reads the file
            note = CHANGED
        except config.Error as exc:     # a page reading config.toml mid-edit closed, and why
            note = str(exc)


def _runs(cfg, harness, model, effort=None):
    """The names the config runs that harness's `model` under, at `effort` if one is given."""
    return [name for name, entry in config.model_entries(cfg).items()
            if (entry.get("harness"), entry.get("model")) == (harness, model)
            and effort in (None, entry.get("effort"))]


def _marked(names):    # the names a model or effort runs under already, after a tick
    return f"{terminal.glyph('done')} {', '.join(names)}" if names else ""


def _logs_in(takes):
    """What a provider with no login reads on a list: `sign in` where its harness says it
    `takes` an account's own, `API key` where a key, else `log in`."""
    return {"sign-in": "sign in", "key": "API key"}.get(takes, "log in")


def _through_choices(cfg, harness, listed, screen, seen=None):
    """`add a subscription`'s first list for `harness`:
    every model its catalog offers (_offered), plus any older release `cfg` already runs, of a
    provider in `listed` with a mode, which it runs now, beside that provider's name; then each
    provider it lists with none, to log in to, by what it takes (_logs_in).  Each is
    ((harness, provider), the model, or None for a login) and the columns it shows, so typing a
    model's name after `/` finds it before a provider that shares it."""
    ready = {provider: name for provider, name, mode, _ in listed if mode}
    running = {model for name in config.offered(cfg)
               if (entry := cfg["models"][name])["harness"] == harness
               and isinstance(model := entry.get("model"), str)}
    choices = []
    for model in _offered(harness, *screen, cfg=cfg, keep=running, seen=seen):
        provider = model["id"].partition("/")[0]
        if provider in ready:
            choices.append((((harness, provider), model),
                            [model["label"], ready[provider],
                             _marked(_runs(cfg, harness, model["id"]))]))
    return choices + [(((harness, provider), None),
                       [name, "" if name == provider else provider, _logs_in(takes)])
                      for provider, name, mode, takes in listed if not mode]


def add_body(picked, choices, at, finding=None):
    """`add a subscription`'s lines, and the choice each list row is: {line: index}.

    Each step chosen so far on a line of its own -- `model  Rocket 1 · Relay` -- and under
    them the step being chosen, its name -- and `/` with what is being found in it, while
    `finding` -- then its choices in columns with `at` highlighted: the steps stack up as they
    are chosen.  On a phone a model's id gives way first, then its
    label, and its mark keeps up to half the row.
    """
    room = terminal.layout_width()
    wide = max(terminal.cells(step) for step in ADD_STEPS)
    lines = [f"  {terminal.pad(step, wide)}  "
             + terminal.cut(" · ".join(filter(None, texts[:2])), room - 4 - wide)
             for step, (_, texts) in zip(ADD_STEPS, picked)]
    lines.append(f"  {ADD_STEPS[len(picked)]}" + ("" if finding is None else f"  /{finding}"))
    columns = list(zip(*(texts for _, texts in choices)))
    widths = [max(map(terminal.cells, column)) for column in columns]
    left = room - 4 - 2 * max(0, len(columns) - 1)
    if len(columns) > 1:
        widths[-1] = min(widths[-1], left // 2)       # the mark keeps up to half the row
        left -= widths[-1]
    for number in range(len(columns) - (len(columns) > 1)):   # the label, then the id
        widths[number] = min(widths[number], max(0, left))
        left -= widths[number]
    places = {}
    for number, (_, texts) in enumerate(choices):
        line = terminal.table_row(texts, widths, indent="    ", kinds=(None, "dim", "dim"))
        places[len(lines)] = number
        lines.append(terminal.highlight(line) if number == at else line)
    return lines, places


@terminal.clicks_its_own
def config_add(cfg, keyboard, through):
    """`config · add a subscription · <through>`, for a harness that runs any provider it can
    log in to (config.provider_hosts): its first list is every model it runs now, then every
    provider it lists with no login (_through_choices).  One of those picked is logged in on
    `keyboard`'s terminal, given back for it, then asked for again, its first model
    highlighted once it has a mode.  The
    model goes in with its provider's table where the config has none: the shipped one where
    the shipped default has it, else that mode, read off what the harness prices its models;
    the model takes that mode as its own where its provider's table says another.

    ↑/↓, k/j and the wheel move, and Enter or a click picks
    a choice -- logs in to a provider, or opens the next step under it -- the key line naming
    which; Space does nothing but after `/`; Enter on an effort adds the model, named from
    its label (config.short_name), and saves.  A model the config runs already is marked, and
    can be added at another effort, never at one it runs it at.  Esc steps back one level, and
    out from the models raises Back.  Nothing is typed, so no model or effort the catalog does
    not offer is ever written.  The new model is offered as orchestrator and as worker at
    once, and holds no seat's role until it is marked there.  The name it was added under, or
    None.  Each list comes up as a page does.
    """
    picked, ats, top, note = [], [0], 0, ""   # (value, texts) of each step chosen; its highlight
    clock = motion.Clock(page=True)
    finding = None                    # typed after `/`: the open list shows only what holds it
    title = f"config · add a subscription · {config.provider_hosts().get(through, through)}"
    screen = (title, lambda: add_body(picked, [], 0)[0])
    listed = pending = None           # `through`'s providers, as (id, name, mode); one logged in
    while True:
        values = [*picked[0][0]] if picked else []    # (harness, provider), then the model
        seen = []
        try:
            if listed is None:
                listed = waited(lambda: config.listed_providers(through), *screen,
                                doing=f"asking {config.provider_hosts().get(through, through)} "
                                      "which providers it has")
            choices = (_through_choices(cfg, through, listed, screen, seen=seen) if not picked else [
                (effort, [effort, _marked(_runs(cfg, through, values[1]["id"], effort))])
                for effort in values[1]["efforts"]])
        except config.Error as exc:
            # drop pending so a failed refresh is not misread as a failed login
            choices, note, listed, pending = [], f"config: {exc}", listed or [], None
        except Back:                  # Esc while a list was asked: back one list
            if not picked:
                raise
            picked.pop()
            ats.pop()
            continue
        if pending and not picked:    # just logged in to: its first model, once it has a mode
            found = [number for number, (((_, provider), model), _) in enumerate(choices)
                     if provider == pending[0] and model and not model.get("older")]
            if found:
                ats[-1], finding = found[0], None
            else:
                ready = any(row[0] == pending[0] and row[2] for row in listed)
                had = any(model["id"].partition("/")[0] == pending[0] for model in seen)
                why = (("has no model to offer" if had else "lists no model")
                       if ready else "is not logged in")
                note = f"{pending[1]} {why}; nothing added"
            pending = None
        if finding:
            choices = [choice for choice in choices
                       if finding.lower() in " ".join(choice[1]).lower()]
        if not choices and not note:
            note = (f"nothing here holds {finding}" if finding
                    else f"the {through} catalog names no model" if picked
                    else f"{through} has no model to offer" if seen or listed
                    else f"{through} lists no model or provider")
        adding = len(picked) == len(ADD_STEPS) - 1
        at = min(ats[-1], max(0, len(choices) - 1))
        older = not picked and bool(choices and choices[at][0][1]
                                    and choices[at][0][1].get("older"))
        keys = terminal.keys("esc back", enter=None if not choices or older else "add" if adding
                             else "log in" if choices[at][0][1] is None else "open")
        terminal.rows_are({number: choice for number, (choice, _) in enumerate(choices)})
        body, places = add_body(picked, choices, None if terminal.away() else at,
                                finding=finding)
        said = ["", *(terminal.styled("  " + part, "dim")
                      for part in terminal.wrap(note, terminal.layout_width() - 2))] if note else []
        room = max(1, terminal.height() - 5 - len(terminal.key_line(keys)) - len(said))
        if finding is None and len(body) > room:      # a list past the screen: find in it
            keys = keys.replace("   esc back", "   / find   esc back")
            room = max(1, terminal.height() - 5 - len(terminal.key_line(keys)) - len(said))
        drawn = next((line for line, number in places.items() if number == at), len(body) - 1)
        top = max(0, min(max(top, drawn - room + 1), drawn, len(body) - room))
        shown = body[top:top + room]
        spots = terminal.frame(title, shown + said, keys, places={
            line - top: (number, []) for line, number in places.items()
            if top <= line < top + room}, drawn=lambda: clock.drawn((), None))
        key = terminal.read_key() if clock.wait() is None else moving(clock)
        if key is None:
            continue                  # a resize, or a while with no key: drawn again
        spot = terminal.under(key, spots)
        if key.name == "point":
            ats[-1] = at if spot.what is None else spot.what     # the highlight on its choice
            continue
        clock.settle()                # a key ends its coming up on its last frame
        act, note = key.name, ""
        if act == "click":
            if spot.what is not None:
                at, act = spot.what, "enter"
            else:
                act = {"⏎": "enter", "enter": "enter", "esc": "esc"}.get(spot.cell, act)
        if act == "eof":
            return None
        if finding is not None and act in ("esc", "backspace", "char", "space"):
            # what is typed after `/` finds; Esc lets the whole list back
            finding = (None if act == "esc" else finding[:-1] if act == "backspace"
                       else finding + (key.char or " "))
            ats[-1] = 0
        elif act == "char" and key.char == "/" or spot.cell == "/":     # the key or `/ find`
            finding, ats[-1] = "", 0
        elif act == "esc":
            if not picked:
                raise Back
            picked.pop()
            ats.pop()
            finding = None
        elif terminal.step(key):
            ats[-1] = min(max(at + terminal.step(key), 0), max(0, len(choices) - 1))
        elif act == "enter" and choices:
            ats[-1] = at
            if not picked and choices[at][0][1] and choices[at][0][1].get("older"):
                continue
            if not picked and choices[at][0][1] is None:     # a provider to log in to
                row = next(row for row in listed if row[0] == choices[at][0][0][1])
                clock.forget()        # the login's screen: the list back from it is as it is
                note = _adapter_verbs(keyboard, through, ("login",), row[1], provider=row[0], cfg=cfg)
                if note is _CANCELLED:
                    note = ""
                elif not note:
                    config.forget_catalog(through)       # its models are listed now
                    listed, pending = None, row          # asked again, for its mode
                continue
            if not adding:
                picked.append(choices[at])
                ats.append(0)
                finding, clock = None, motion.Clock(page=True)     # the next list comes up
                continue
            (harness, provider), model = values
            effort, taken = choices[at][0], _runs(cfg, harness, model["id"], choices[at][0])
            if taken:
                note = f"{', '.join(taken)} runs {model['id']} at {effort} already"
                continue
            before = copy.deepcopy(cfg)
            entry = config.model_entry(
                harness, model["id"], model["label"], effort=effort, provider=provider)
            name = config.short_name(cfg, model["label"], entry)
            config.bring_in(cfg, {name: entry}, _stood)
            config.take_in(cfg, entry, next(row for row in listed if row[0] == provider))
            note = _saved(cfg, cfg, before)
            if not note:
                return name


def _tty_fd(stream):    # its descriptor where it is a terminal: a stand-in's True is 1 but no descriptor
    with suppress(AttributeError, OSError, ValueError):
        return fd if type(fd := stream.fileno()) is int and os.isatty(fd) else None


def _adapter_verbs(keyboard, harness, verbs, picked, account=None, provider=None, new=False,
                   hint="", cancel_on_interrupt=False, cfg=None, unfinished=None):
    """Each of `verbs` of `harness`'s adapter (one with its words, `login again`), run as
    install.sh runs them, for `account`'s
    login when one is named and of `provider` when one is (config.provider_env), with the
    terminal given back for them, each said in one line as it starts (naming `account`'s
    recorded email when logging in an existing subscription), and taken again after: a
    login, last of them, that exits 0 takes it at once to wait (_wait_job) on whether its
    harness has that login now (`seat_auth`), and one it says it has not did not finish.  The
    first that fails ends them, and waits until what it said has been read: what to say about
    it under the matrix, or "".  A bare Esc (also the terminal's interrupt key with
    `cancel_on_interrupt`) at a login stops it
    (pty_relay.run_cancellable) and ends them unsaid, unwaited: _CANCELLED.  With `new`,
    `account` is a name no subscription lists yet, and one that fails or is stopped first takes
    what the harness made for it with it (its adapter's `forget`): a login nobody lists is one
    nobody signs out, and ^C or a closed terminal can end that wait.  No verbs is nothing to
    run, and the terminal stays."""
    if not verbs:
        return ""
    guarded = cfg is not None and provider
    path = config.HOME / config.CONFIG_NAME
    if any(v.startswith("login") for v in verbs):
        providers = cfg.get("providers") if isinstance(cfg, dict) else None
        slot, others = account or config.DEFAULT_ACCOUNT, {}
        if provider and provider in (providers or {}) and any(
                acc != slot for acc in config.accounts(cfg, provider) or [config.DEFAULT_ACCOUNT]):
            try:
                others = _wait_job(
                    lambda: logins.other_emails(cfg, provider, exclude=slot, asker=harness),
                    "signing in", f"checking {picked}'s subscriptions", back=True)
            except Back:
                return _CANCELLED       # before the login as at it: nothing has run yet
        forbid = logins.forbid_env(others)
        if guarded:
            # A first login must stage too: a second can arrive while it is open.
            forbid[logins.FORBID_EMAILS_ENV] = forbid[logins.FORBID_EMAILS_ENV] or "\n"
            forbid.update(AGENTKIT_GUARD_CONFIG=str(path), AGENTKIT_GUARD_STATE=str(config.STATE),
                          AGENTKIT_GUARD_NAME=config.provider_name(cfg, provider)
                          if isinstance(providers, dict) else picked)

    def check_login():
        if harness_plugin(harness).seat_auth(account, provider)[0] is False:
            return 1, ""
        fresh = cfg
        if guarded and path.exists():
            with suppress(config.Error):
                loaded = config.load()
                if provider in (loaded.get("providers") or {}):
                    fresh = loaded
        if guarded and (duplicate := logins.duplicate_of(fresh, provider, account, asker=harness)):
            email = logins._clean_email(duplicate[0]) or "This email"
            other = logins._clean_text(duplicate[1])
            where = f"as {other}" if other else "on another subscription"
            return 1, f"{email} is already added {where}"
        return 0, ""

    def adapter_env():
        env = {k: v for k, v in config.child_env().items() if not k.startswith("AGENTKIT_GUARD_")
               and k not in (logins.FORBID_EMAILS_ENV, "AGENTKIT_LOGIN_HOMES")}
        env.update(config.account_env(account))
        env.update(config.provider_env([provider] if provider else []))
        return env

    # the terminal is theirs, their own lines on it, never an ak screen with a moving rule over
    # them: an installer that asks something (a password, a yes) is seen asking.  The owner,
    # 30 Nov 2026, asked whether an install should wait under that rule as ak's waits do: "Leave it"
    keyboard.give()
    failed = dup_msg = ""
    if sys.stdout.isatty() and os.environ.get("TERM", "dumb") != "dumb":
        # a screen of their own: the screen given back still shows the last sign-in's lines
        print("\033[2J\033[H", end="", flush=True)
    for verb in verbs:
        # a harness can take seconds to draw its own screen, and a blank one reads as hung
        if verb == "install":
            opening = f"Installing {config.harness_name(harness)}…"
        else:
            email = logins.whose(provider, account) if provider and not new else None
            # strip space separators only, never edge controls like \n or \t
            email = (email.strip() if isinstance(email, str)
                     and all(ch.isprintable() or unicodedata.category(ch) == "Zs"
                             for ch in email) else "")
            who = f" as {email}" if email and email.isprintable() and _writes(email) else ""
            opening = f"Opening {config.harness_name(harness)} to log in{who}…"
            if hint:
                opening += "\n" + hint
        print(opening, flush=True)
        # ^C at a sign-in that waits on a code without taking the keys reaches
        # the whole foreground group: it ends that sign-in, not the menu.  A handler, unlike
        # SIG_IGN, is not inherited by the harness.
        interrupt = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            # an install is the menu's own and ends with it; a browser a sign-in opens is the
            # owner's, and outlives it (`owner`)
            login = verb.startswith("login")
            argv = [str(config.adapter(harness)), *verb.split()]
            base = adapter_env()
            env = {**owner.unmarked(base), **forbid} if login else base
            if login and guarded:
                env["AGENTKIT_GUARD_ADAPTER"] = argv[0]
                env["AGENTKIT_LOGIN_HOMES"] = json.dumps({
                    k: v for k, v in env.items() if k.endswith(("_HOME", "_DIR"))})
            if login and _tty_fd(sys.stdin) == 0 and _tty_fd(sys.stdout) == 1:
                code, cancelled = pty_relay.run_cancellable(
                    argv, env=env, cancel_on_interrupt=cancel_on_interrupt)
            else:
                code, cancelled = subprocess.run(argv, env=env).returncode, False
            if not (code or cancelled) and login:
                # a sign-in cut short can still exit 0: it finished unless
                # the harness says it has no login for it now -- no answer lets it stand.  Asking
                # can take seconds, so ak's own screen waits on it: the login's lines standing
                # still read as hung
                keyboard.take()
                code = 1
                try:
                    doing = f"checking the {config.harness_name(harness)} login"
                    code, dup_msg = _wait_job(check_login, "signing in", doing)
                finally:
                    if code:          # it did not stand: its lines, and what ended it, to be read
                        keyboard.give()
        except (config.Error, OSError) as exc:
            print(f"{harness}: {exc}")
            code, cancelled = 1, False
        finally:
            signal.signal(signal.SIGINT, interrupt)
        if code or cancelled:
            failed = (_CANCELLED if cancelled else dup_msg or unfinished or
                      f"{config.harness_name(harness)} {verb} did not finish; {picked} is not added")
            if new:
                try:
                    subprocess.run([str(config.adapter(harness)), "forget"], env=adapter_env(),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
                except (config.Error, OSError):
                    pass              # no adapter to run: nothing ran to make anything either
            if dup_msg:
                pause(dup_msg)
            elif not cancelled:
                pause()
            break
    keyboard.take()
    return failed


def sign_in(cfg, keyboard, picked, key=None):
    """Run `login again` for `picked` (provider, account, label) on the harness the row
    offered. Ask a finished login its end (_renewed) and what it has left at once."""
    provider, account, label = picked
    login = provider, account or config.DEFAULT_ACCOUNT
    # A wait can arrive, change harness or end between the draw and Enter or a click.
    if key_harness(login) != key:
        return ""
    harness = key or logins.harness(cfg, provider)
    # The old login can still pass auth even after a sign-in interrupted with ^C exits 0.
    hint = "Open the link in a private window on the device with your physical security key."
    if failed := _adapter_verbs(keyboard, harness, ("login again",), label, account, provider,
                                hint=hint if key else "", cancel_on_interrupt=bool(key),
                                cfg=cfg, unfinished=f"{label}'s sign-in did not finish"):
        return "" if failed is _CANCELLED else failed
    ended = time.time()
    # A new request that appeared during sign-in never had its key login opened.
    if key_harness(login) in (None, key):
        _renewed(cfg, *login, label)
        with suppress(Back, config.Error, OSError):
            waited(lambda: usage.signed_in(cfg, *login, ended), f"config · {label}",
                   doing=f"reading what {label} has left")
    return ""


def _renewed(cfg, provider, account, label):
    """`provider`'s `account` login, read `label`, just made or made again in ak, asked its end
    (logins.renewed) under a wait no key leaves (waited): the page drawn before the answer would
    have no owner or plan for its line."""
    waited(lambda: logins.renewed(cfg, provider, account), f"config · {label}",
           doing=f"asking {label}'s login", back=False)


def _add_subscription(cfg, keyboard, provider, listed, picked):
    """Another subscription of `provider`, `picked` being the name it will get: its harness's
    login, run on the terminal under the account name last in `listed`, new (_adapter_verbs),
    then `listed` as the provider's `accounts` -- the ones it had, `default` when it had none,
    and that name.  Its harness is its models' or, with none left, the shipped default's
    (config.provider_harnesses).  A login that fails or is stopped adds nothing.  What to say
    under the matrix, "", or _CANCELLED."""
    harnesses = config.provider_harnesses(cfg, provider)
    if not harnesses:
        return f"config: no model names a harness for [providers.{provider}]"
    failed = _adapter_verbs(keyboard, harnesses[0], ("login",), picked, listed[-1], provider,
                            new=True, cfg=cfg)
    if failed:
        return failed
    before = copy.deepcopy(cfg)
    cfg["providers"][provider]["accounts"] = listed
    return _saved(cfg, cfg, before)


@terminal.clicks_its_own
def config_add_provider(cfg, keyboard):
    """`+ add a subscription` on `c`, read as `Subscriptions` is: each company's name bold over
    what it adds (company_name), each row named as `Subscriptions` will name it once added, and
    Enter or a click adding it.  First one more subscription of each provider the config has, in
    the order `Subscriptions` lists them (`Zeta II`, config.account_label), which is only
    logged in and listed (_add_subscription), where its harness keeps more than one login
    (config.one_login); then each provider the shipped default has and the config has not, put
    in the way it ships, so nothing is typed; then `another provider` under each harness that
    runs any provider it can log in to (config.provider_hosts), standing in for those shipped on
    it: picked, it is installed where its program is missing, then `config_add` through it
    picks the provider, logs it in, and adds the model, Esc there coming back here.  Each is
    signed in under a new random account name (`fresh`), so its login starts empty and the
    owner picks the account signed in to; one that does not finish leaves nothing of it
    (_adapter_verbs), and a bare Esc at it comes back here.

    A new provider's harness, the shipped default's for it, is installed when its program is
    nowhere to be found, then logged in: each its adapter's own verb, run as install.sh runs
    them, with the terminal given back for it and taken again after.  Then its shipped
    [providers.*] table goes in, listing that one account,
    with the first model its harness's catalog offers (_offered),
    under the name and at the effort the shipped default gives that provider's first model --
    `spark`, and the effort or the nearest one it takes -- so a `usage_model` in that table
    names it.  It holds no seat's role until it is marked there.  Where a model of that name
    is here already nothing is installed or added, since the table would name that model
    instead.  A verb that fails adds nothing, and waits until what it said has been read.  Esc
    goes back with nothing done.  It comes up as a page does.  What to say under the matrix, or
    "".
    """
    shipped, hosts = config.shipped(), config.provider_hosts()
    # Random, never `default` nor the next free name: a login once on disk under either would
    # call the new subscription logged in, on an account nobody chose.
    fresh = os.urandom(3).hex()
    offers = []       # (company, row, what it adds), one row a company, as the page lists them
    for name in cfg["providers"]:
        harnesses = config.provider_harnesses(cfg, name)
        if harnesses and config.one_login(harnesses[0]):
            continue                  # _add_subscription's login would be refused
        listed = [*(config.accounts(cfg, name) or [config.DEFAULT_ACCOUNT]), fresh]
        offers.append((company_name(cfg, name), config.account_label({"providers": {name: {
            "name": config.provider_name(cfg, name), "accounts": listed}}}, name, fresh),
            ("more", name, listed)))
    offers += [(company_name(shipped, name), config.provider_name(shipped, name),
                ("new", name, None)) for name in shipped.get("providers") or {}
               if name not in cfg["providers"]
               and hosts.keys().isdisjoint(config.provider_harnesses(shipped, name))]
    offers += [(label, "another provider", ("through", harness, None))
               for harness, label in hosts.items()]
    rows, here, top = [("row", number) for number in range(len(offers))], ("row", 0), 0
    clock = motion.Clock(page=True)
    while True:       # Esc in a harness's list comes back here, that harness highlighted
        body, places, at = [], {}, None if terminal.away() else here
        room = terminal.layout_width()
        # wrapped, so a line the terminal would wrap never moves the next under another's place
        for number, (company, row, _) in enumerate(offers):
            body += [terminal.styled(part, "bold") for part in terminal.wrap(company, room)]
            for line, part in enumerate(terminal.wrap(row, room - 2)):
                places[len(body)] = (("row", number), [])
                body.append(terminal.highlight(f"  {part}", mark=not line)
                            if at == ("row", number) else f"  {part}")
        act, here, _, top = matrix_key("config · add a subscription", body, places, rows, here,
                                       top, "", terminal.keys("esc back", enter="add"),
                                       clock=clock)
        if act == "back":
            return ""
        if act != "enter" or not offers:
            continue
        _, picked, (kind, name, listed) = offers[here[1]]
        if kind == "through":
            failed = _adapter_verbs(keyboard, name, () if config.harness_present(name)
                                    else ("install",), picked)
            if not failed:
                try:
                    config_add(cfg, keyboard, through=name)
                except Back:
                    continue
            return failed
        fresh = os.urandom(3).hex()   # another each try: a `forget` that failed left the last one's login
        if kind == "more":
            failed = _add_subscription(cfg, keyboard, name, [*listed[:-1], fresh], picked)
        else:
            try:
                harness, first = config.provider_harness(shipped, name)
            except config.Error as exc:
                return f"config: {exc}"
            if first in cfg["models"]:
                return f"{picked} adds its model as {first}, and a model has that name; nothing added"
            verbs = () if config.harness_present(harness) else ("install",)
            failed = _adapter_verbs(keyboard, harness, (*verbs, "login"), picked, fresh, name,
                                    new=True, cfg=cfg)
            if not failed:
                break
        if failed is not _CANCELLED:
            return failed
        clock.forget()                # the login's screen: the list back from it is as it is
    table, seen = {**shipped["providers"][name], "accounts": [fresh]}, []
    try:              # its models are the ones its new login lists
        models = _offered(harness, "config · add a subscription", provider=name,
                          cfg={**cfg, "providers": {**cfg["providers"], name: table}},
                          seen=seen)
    except Back:
        return ""                     # Esc while its catalog was asked: nothing added
    if not models:
        return (f"no model to offer for {picked}; {picked} is not added" if seen
                else f"the {harness} catalog names no model; {picked} is not added")
    model, before = models[0], copy.deepcopy(cfg)
    entry = config.model_entry(
        harness, model["id"], model["label"],
        effort=_nearest(shipped["models"][first].get("effort"), model["efforts"]), provider=name)
    added = config.short_name(cfg, first, entry)
    if table.get("usage_model") == first:
        table["usage_model"] = added
    cfg["providers"][name] = table
    config.bring_in(cfg, {added: entry}, _stood)
    return _saved(cfg, cfg, before)


@terminal.clicks_its_own
def config_remove_provider(cfg, picked):
    """`− remove` under a row of `Subscriptions` (subscription_acts): `picked`, its subscription as
    (provider, account, label), `Remove <provider> and its models?` for its provider's last
    one, `Remove <subscription>?` for any other, the usual login too, asked under its name,
    `Keep` picked and Esc keeping it, `Remove` fading the card out (fade_out) before it goes.
    config.remove_provider takes a provider's table, its models and their places in
    [defaults], and with its table goes its meter; a subscription leaves only the provider's
    `accounts`.  Once saved, the subscription that went is signed out on this machine
    (_signed_out) under a wait no key leaves (waited).  Ask only for a removal the config
    allows.  What to say under the screen, or "".
    """
    (name, account, label), title = picked, f"config · {picked[2]}"
    # a provider listing no subscription has its usual login alone
    last = len(config.accounts(cfg, name)) < 2
    if last and len(cfg["providers"]) < 2:
        return "the config needs one provider"
    after = copy.deepcopy(cfg)
    try:
        if last:
            config.remove_provider(after, name)
        else:
            after["providers"][name]["accounts"].remove(account)
    except (config.Error, OSError) as exc:
        return str(exc)
    shown = config.provider_name(cfg, name) if last else label
    question, means = REMOVE_PROVIDER_ASK if last else REMOVE_SUBSCRIPTION_ASK
    clock, leaving = motion.Clock(), []     # the page's own: the card on it comes up

    def asked(card, keys):
        top = framed(clock, title, card, 0, card, keys)
        leaving[:] = range(top, top + len(card))
        return top
    if not asking(clock, asked)(question.format(shown), means, "Remove"):
        return ""
    fade_out(clock, leaving)
    before, harness = cfg.copy(), logins.harness(cfg, name)
    cfg.update(after)

    def remove():
        # _saving would put the dismissed card back after a slow save.
        return _write_config(cfg, cfg, before) or _signed_out(harness, name, account, label)
    return waited(remove, title, doing=f"signing out {label}", back=False)


def _signed_out(harness, provider, account, label):
    """`provider`'s subscription `account`, read `label`, signed out on this machine by
    `harness`'s adapter's `logout`.  What to say under the screen while it is still on it: the
    last line its adapter said, and the command that signs it out by hand, which names its
    account even when empty, as a seat's shell has one of its own; or ""."""
    env = {**config.account_env(account), **config.provider_env([provider])}
    try:
        done = subprocess.run([str(config.adapter(harness)), "logout"],
                              env={**config.child_env(), **env}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if not done.returncode:
            return ""
        said = (done.stderr.strip().splitlines() or [""])[-1]
    except (config.Error, OSError) as exc:
        said = str(exc)
    by_hand = " ".join([*(f"{key}={shlex.quote(value)}" for key, value in env.items()),
                        shlex.quote(str(config.adapter_path(harness))), "logout"])
    return (f"{label}'s login is still on this machine{f' ({said})' if said else ''};"
            f" sign it out with {by_hand}")


@terminal.clicks_its_own
def config_spend_reset(cfg, picked, kind, on_spent):
    """`→ spend a reset` on a subscription's row: one usage-limit reset spent,
    by hand, on `picked`, its subscription as (provider, account, label), of `kind` where its
    reading names kinds.  usage.replenish spends it where it still holds one and reads the
    meters back into the cache, so its meter shows the week that came back; Esc while it is
    spent lets it finish.  Where its answer says one was spent it calls `on_spent()`.  What to
    say under the matrix: its name, what its cell on the `ak` screen says now (`usage_cells`),
    what each cap its provider names has left (`scoped_notes`: a Fable reset leaves the week's
    cell as it was) and the resets still in hand (`in_hand`),
    `Acme · 60% left · Fable 100% left · 1 weekly, 2 Fable resets in hand`."""
    title = f"config · {picked[2]}"
    name, account, label = picked
    try:
        spent, _ = waited(lambda: usage.replenish(cfg, name, account=account, kind=kind), title,
                          doing=f"spending a {kind + ' ' if kind else ''}reset of {label}")
    except Back:
        return ""
    if not spent:
        return f"{label}: no reset was spent"
    on_spent()
    rows = usage_rows(cfg)
    prov, said = next((row[2], cell[3]) for row, cell in zip(rows, usage_cells(cfg, rows=rows))
                      if cell[:2] == (name, label))
    week, _, readable, *_ = reading(cfg, name, prov, time.time())
    return " · ".join(filter(None, (label, said, *scoped_notes(cfg, name, readable, week)[0],
                                    in_hand(prov))))


def subscription_acts(cfg, keyboard, row, ends, on_spent, key=None, price=None):
    """What subscription `row`, one of usage_rows', offers, keyed by (action, harness or reset kind).
    Each returns what to say under the screen or "". Offer `log in again` while its own login
    needs a security key (`key`, the waiting harness), ends soon or has ended (`ends`, login_notes'
    as drawn), where it can sign in afresh (config.signs_in_again), `spend a reset` while it
    holds one that a model of it can use (config_spend_reset, telling `on_spent`) -- where its
    reading names kinds, `spend a Fable reset` for each it can spend
    now, in its order -- and `remove` (config_remove_provider), plus `enter its price` when `price`
    gives `(plan, enter)`.  A login whose harness's
    `auth seat` refuses it reads as ended (`logins.ending`), so it is offered here through
    `ends` whether or not an end was recorded."""
    name, label, prov, account = row
    # its label as usage_cells has it, which config_spend_reset reads its week back by
    picked = (name, account, label)
    harness = key or (ends and logins.harness(cfg, name))
    acts = {}
    if harness and config.signs_in_again(harness, account):
        acts["login", key] = lambda: sign_in(cfg, keyboard, picked, key=key)
    if price is not None:
        acts["price", price[0]] = price[1]
    if in_hand(prov) and usage.uses_resets(cfg, name):
        kinds = prov.get("reset_kinds")
        spends = [item["kind"] for item in kinds if item.get("usable")] if kinds else [None]
        for kind in spends:
            acts["spend", kind] = lambda kind=kind: config_spend_reset(cfg, picked, kind, on_spent)
    acts["remove", None] = lambda: config_remove_provider(cfg, picked)
    return acts


@terminal.clicks_its_own
def config_subscriptions(cfg, keyboard, whose=None):
    """`Subscriptions` on `c`: a table (`tables.laid`) of each subscription, then in as many lines
    whichever is lit what else its login says, then `+ add a subscription`
    (config_add_provider), opened on the row of subscription `whose`, wherever that is in
    usage_rows order, as Enter or a click on its meter opens it, on the ak screen, `c` and a
    new seat's models alike, else on the first.  The row the keys or the pointer are on shows
    its meter, then its acts (subscription_acts), ←/→ or the pointer moving, Enter or a click
    running one, the key line naming it.  One an act adds is asked whose it is (_renewed),
    then pointed at, its row asking whether its plan's price is right (`fresh`).  The page
    comes up as `c` does, and anew once a login is removed on it.
    The act lit (`on`) is kept by what it is, so one going from under
    it lights nothing in its place.  A meter glides to a new reading on its line as drawn here
    (`meter_moves`).

    Whichever screen opens it, it is made of config.toml read as it opens, `cfg` where that will
    not load, held as `c` holds it (holding), so a save over the file changed since writes nothing
    and closes the page; what was held before is held again after.  What to say under the
    screen back: CHANGED, or ""."""
    global _held
    outer, _held = _held, (cfg, NOT_READ)
    try:
        with _HubWake() as hub:
            return _subscriptions(holding(cfg), keyboard, whose, hub)
    except Changed:
        return CHANGED
    finally:
        _held = outer


def _subscriptions(cfg, keyboard, whose, hub=None):
    """config_subscriptions' page over `cfg`, read until Esc."""
    hub = hub or _HubWake()           # none handed: one never subscribed, no word wakes it
    here = ("sub", metered(whose, usage_rows(cfg)) or 1)
    opened, on, top, said, seen, places, flash = None, None, 0, "", None, None, None
    fresh = None                      # the login just added, until its question is answered
    clock = motion.Clock(page=True)
    while True:
        was, cfg = cfg, _reread(cfg)
        if cfg is not was and here[0] == "sub":     # read again: the highlight stays on its login
            mine = dict(enumerate(map(subscription, usage_rows(was)), 1)).get(here[1])
            here = ("sub", metered(mine, usage_rows(cfg)) or here[1])
        subs, width = usage_rows(cfg), terminal.layout_width()
        terminal.rows_are({("sub", number): subscription(sub) for number, sub in enumerate(subs, 1)})
        ids = [*(("sub", number) for number in range(1, len(subs) + 1)), ("row", "add")]
        here = here if here in ids else ids[-1]      # its row removed: onto the last
        # a subscription's line, whichever row it is on now, opens lit as SUBSCRIPTION_ACTS says
        whose = subscription(subs[here[1] - 1]) if here[0] == "sub" else None
        runs = [run for run in run_records(rest_may_lag=True) if "login_wait" in run[1]]
        if here[0] != "sub":
            opened, on = None, None
        at = None if terminal.away() else here
        lit = at[1] if at and at[0] == "sub" else None
        # one reading of the wall clock, so the lines at rest and each frame are of these cells
        now = time.time()
        ending, cells = login_notes(subs, now), usage_cells(cfg, now, subs)
        told, beside, offers, none = [], [], [], "–" if terminal.utf8() else "-"
        costs, total = plan_costs(cfg, subs, ending)
        prices, total = price_cells(cfg, [plan for *_, plan in ending], costs, total, none)
        named, visible = [("", "plan", prices[0])], {}
        for number, sub in enumerate(subs, 1):
            name, label, prov, _ = sub
            login, (week, why, *_) = subscription(sub), reading(cfg, name, prov, now)
            # its acts, email and plan from the one read of the logins its meter was drawn by
            ends, email, raw_plan = ending[number - 1]
            was_plan = money.plan_before(cfg, name, sub[3], raw_plan, prov)
            waits = key_harness(login, runs)
            plan = terminal.plain(plan_name(cfg, name, raw_plan) if raw_plan else none)
            month = bool(week and (usage._number(week.get("window_secs")) or 0) > week_meters.WEEK)
            named.append((terminal.cut(label, 12), plan, prices[number]))
            beside.append((ends or was_plan, month, usage.reset_when(week, now) or none))
            notes = [note.removeprefix(terminal.plain(why or resets_note(week, now)))
                     .removeprefix(" · ") for _, note in limit_notes(cfg, name, prov, now)]
            says = [(waits and "physical security key required", "amber"),
                    (ending_note(email, ends) if ends else email, "amber" if ends else "dim"),
                    (f"needs you: {price_note(cfg, name, was_plan, raw_plan)}, no price in "
                     f"{CURRENCY_NAMES[money.currency(cfg)]}" if was_plan else "", "amber"),
                    (in_hand(prov).replace("in hand", "saved"), "info")]
            told.append(told_lines([*says, *((note, "dim") for note in notes if note not in (
                in_hand(prov), cells[number - 1][3]))], width - 2))

            def on_spent(login=login):
                clock.touch(("spent", login))
                if (was := (seen or {}).get(("usage", login))) is not None:
                    clock.seen = {("usage", login): (was[0], None, None)}

            def enter_price(provider=name, plan=raw_plan, wide=terminal.cells(prices[0])):
                keys = terminal.keys("esc back", enter="save", move=False)

                def draw(line, empty=False):      # a resize too, whatever `body` was drawn for
                    size, room = terminal.cells(line), terminal.layout_width()
                    lines, spots = drawn(cells, typed=" " * (wide - size) + line, empty=empty)
                    lines += [text for text in footer() if terminal.cells(text) <= room]
                    first, room = matrix_page(lines, spots, here, top, (), keys)
                    terminal.frame("config · subscriptions", lines[first:first + room], keys)
                    return 3 + lit - first, spots[lit][1][0][1] - size * empty
                return price_field(cfg, provider, plan, draw, wide)

            cost = costs[number - 1]
            if login == fresh and (waits or raw_plan and cost is None):
                fresh = None
            if login == fresh and cost is not None:
                acts = visible[ids[number - 1]] = {
                    ("keep", usage.amount(money.currency(cfg), cost)): lambda: "",
                    ("other", None): enter_price}
            else:
                acts = subscription_acts(cfg, keyboard, sub, ends, on_spent, key=waits,
                                         price=(raw_plan, enter_price) if raw_plan else None)
            offers.append((was_plan, waits, acts))

        def filled(cells, last=3):        # `last` of the columns before its bar
            return [(*named[0][:last], "left this week", "new week"), *(
                (*name[:last], week_cell(*cell[2:], warn, month), when)
                for name, cell, (warn, month, when) in zip(named[1:], cells, beside))]
        # a price is pressed in its own cell; its column goes before `new week` does or any row's
        # words cover its bar, but for the question's, which ask about it, and the sum before the
        # page is too short for the lines under it
        priced = tables.clear(filled(cells), [[act_word(act) for act in acts if act[0] not in (
            "price", "keep", "other")] for _, _, acts in offers], width)
        tall = max([1, *map(len, told)])
        if not priced or len(named + total) + tall + 3 > page_room(note_lines(said), "esc back"):
            total = []
        acts = {}
        if lit:
            asked, key, acts = offers[lit - 1]
            # its price's cell comes before its words; gone, only one asked for is offered, a word
            acts = {act: acts[act] for act in sorted(acts, key=lambda a: priced and a[0] != "price")
                    if priced or asked or act[0] != "price"}
            line = whose, at in visible     # the question and the usual acts each open once
            if not opened or line != opened[0]:
                on = min((a for a in acts if a[0] in ("keep", "login", "price")), default=None)
            elif (on and on[0] == "login") or (on is None and key and key != opened[1]):
                on = ("login", key)     # a new key request lights sign-in only once
            opened = line, key
            on = on if on in acts else None
            visible[at] = acts
        choices, lights, coming = list(acts), {}, set()
        # `typed`: its price's cell, however narrow, lit unless `empty`, its list price dim there
        def drawn(cells, was=None, typed=None, empty=False):
            last = 3 if priced or typed else 2
            head, *rows = filled(cells, last)
            words = {row: [(act_word(act), (subscription(subs[row[1] - 1]), act)) for act in offered]
                     for row, offered in visible.items()}
            if typed:
                rows[lit - 1] = (*rows[lit - 1][:2], typed, *rows[lit - 1][3:])
                words[at] = words[at][:1]
            return tables.laid(
                head, (last + 1, 1, *[3] * bool(typed)),
                [*zip(ids, rows), *((None, ("", "", text, "", "")) for text in total)],
                terminal.layout_width(), at, words, None if empty else 0 if typed else
                choices.index(on) if on in acts else None, was,
                own=2 if typed or priced and choices and choices[0][0] == "price" else None)
        body, places = drawn(cells, places)
        moves = meter_moves(subs, cells, range(1, len(subs) + 1),
                            lambda shown, kept=places: dict(enumerate(drawn(shown, kept)[0])))
        # lit by a reset spent on it, after its meter's moves so a running glide goes first
        for spot, (sub, cell) in enumerate(zip(subs, cells), 1):
            if barred(*cell[2:]):
                spent = ("spent", subscription(sub))
                moves.append((spot, spent, None, meter_lit(
                    body[spot], lambda began, spent=spent: lights.__setitem__(spent, began),
                    clock.touched.get(spent) == math.inf)))
        # logins just added come up on their first draw back, over any glide of their own
        def came(key, line):
            def start(clock, row, since, _):
                if since + motion.FADE <= motion.moment():
                    return
                prev = clock.cells.get((row, 1))
                if not prev:
                    motion.fading(line)(clock, row, since, None)
                    if (row, 1) in clock.cells:
                        coming.add(key)
                    return

                def fade(now, text):
                    return terminal.fade(text, 1 - motion.eased((now - since) / motion.FADE))

                def at(now, other=prev[0]):
                    text = other(now)
                    clear = text.endswith("\033[K")
                    faded = fade(now, text.removesuffix("\033[K") if clear else text)
                    return f"{faded}\033[K" if clear else faded
                until = None if prev[1] is None else max(since + motion.FADE, prev[1])
                clock.start([(row, 1)], at, until, effect=fade)
                if clock.cells.get((row, 1)) == (at, until):
                    coming.add(key)
            return start
        moves += [(spot, key := ("added", subscription(sub)), True, came(key, body[spot]))
                  for spot, sub in enumerate(subs, 1)]

        def footer():
            lines = ["", *(told[lit - 1] if lit else []), *[""] * tall][:tall + 1] if subs else []
            add = "  + add a subscription"
            return [*lines, "", terminal.highlight(add) if at == ("row", "add") else add]
        body += footer()
        places[len(body) - 1] = (("row", "add"), [(1, width, None)])
        keys = terminal.keys("esc back", enter="open" if here[0] == "row" else
                             "change the " * (priced and on[0] == "price") + act_word(on)
                             if on in acts else None)
        # every STIR as the main screen and `c`, so a reading that lands -- one just added --
        # shows, gliding there
        act, moved, clicked, top = matrix_key("config · subscriptions", body, places, ids, here,
                                              top, said, keys, timeout=STIR, marks=0,
                                              clock=clock, moves=moves, wake=hub.fd,
                                              flash=(here, choices.index(on))
                                              if flash and on in acts else None)
        # a spend's light and an added login's rise are the page back's, kept while each draw
        # moves them: a draw leaving one unmoved, off the page or nothing moving, ends it, so no
        # later draw (a resize) starts it late
        if clock.up is not None:
            clock.touched = {key: lights.get(key, since) for key, since in clock.touched.items()
                             if (key[0] != "spent" or key in lights)
                             and (key[0] != "added" or key in coming)}
        if clicked is not None:
            if moved != at:           # a standing answer can be pressed from another row
                at, lit, acts = moved, moved[1], visible[moved]
                visible = {at: acts}
                choices = list(acts)
                opened = (fresh, True), None
            on = choices[clicked]
        here, flash = moved, None
        if act is None:
            hub.drain()               # the warm server's word, if one woke it, taken
            continue                  # a resize or the pointer: drawn again
        said = ""
        if act == "back":
            return ""
        if act in ("left", "right") and acts:
            step = 1 if act == "right" else -1
            on = terminal.moved(on, [None, *choices], (), step)     # None, the login itself, first
        elif (act == "enter" or clicked is not None) and (on in acts or here[0] == "row"):
            before, seen = list(map(subscription, subs)), clock.seen
            clock.forget()            # a card or a sign-in: the page back is drawn as it is
            said = acts[on]() if here[0] == "sub" else config_add_provider(cfg, keyboard)
            flash, said = isinstance(said, New), said or ""
            rows = usage_rows(cfg)
            after = list(map(subscription, rows))
            added = [number for number, login in enumerate(after, 1) if login not in before]
            for number in added:      # whose login it is, for its line, then coming up on draw
                _renewed(cfg, *after[number - 1], rows[number - 1][1])
                clock.touch(("added", after[number - 1]))
            if here[0] == "sub" and on[0] in ("keep", "other"):
                fresh = None
            if added:
                here, fresh = ("sub", added[0]), after[added[0] - 1]
            # a login removed on its own card is never on screen as it goes, so the page comes
            # up anew instead of fading its row: the owner, 2 Dec 2026, "Keep as built", the
            # old page drawn back to fade it having put clicks a row off through five reviews
            if any(login not in after for login in before):
                clock = motion.Clock(page=True)


def plan_costs(cfg, rows, ending):
    """What each of `rows` costs a month (money.price) on the plan `ending` (login_notes) names,
    None with no plan read or no price known, and the sum of those known, None of none."""
    costs = [money.price(cfg, row[0], plan, money.currency(cfg)) if plan else None
             for row, (*_, plan) in zip(rows, ending)]
    known = [decimal.Decimal(str(cost)) for cost in costs if cost is not None]    # cents add up
    return costs, sum(known) if known else None


def subscriptions_value(cfg, rows):
    """`Subscriptions`' value on `c`: how many logins `rows` (usage_rows) are, and the sum its page
    ends its prices with."""
    _, total = plan_costs(cfg, rows, login_notes(rows))
    said = [f"{len(rows)} login{'' if len(rows) == 1 else 's'}"]
    if total is not None:
        said.append(f"{usage.amount(money.currency(cfg), total)} a month")
    return [[(text, "muted")] for text in said]


def price_cells(cfg, plans, costs, total, none):
    """The `costs` of `plans` and their `total` (`plan_costs`) under the column's name: `none` with
    no plan read, `?` with no price known; and, of several known, the lines of their sum."""
    code = money.currency(cfg)
    cells = [f"{usage.SIGNS[code] if terminal.utf8() else code} a month",
             *(none if not plan else "?" if cost is None
               else usage.amount("", cost) for plan, cost in zip(plans, costs)),
             usage.amount("", total or 0)]
    wide = max(map(terminal.cells, cells))
    *cells, total = [terminal.pad(cell, wide, right=True).replace(
        "?", terminal.styled("?", "amber")) for cell in cells]
    rule = terminal.styled(terminal.share_parts(0, wide)[1], "border")
    return cells, [rule, total] if len(costs) - costs.count(None) > 1 else []


def week_cell(left, said, warn, month):
    """`usage_cells`' (left, said) as `left this week`, amber where it `warn`s, ever as wide."""
    if barred(left, said) and not month:
        full, rest = terminal.share_parts(left / 100, 14)
        return ((terminal.styled(full, "amber") if warn else full)
                + terminal.styled(rest, "border") + f"{left}%".rjust(5))
    said = (f"{left}% this month" if barred(left, said) else terminal.plain(said)
            if left is not None or said[:1] == "—" else "used up")
    shown = terminal.styled(said, "amber" if warn else "dim") if warn or left is None else said
    return shown + " " * max(0, 19 - terminal.cells(said))


def told_lines(told, room):
    """`told`'s parts, (text, kind) each, ` · ` apart in dim, wrapped in `room` cells, never cut."""
    said = []
    for text, ink in ((text and terminal.plain(text), ink) for text, ink in told):
        said += [(" · ", "dim")] * bool(said and text) + [(text, ink)] * bool(text)
    # wrapping keeps every other character in order: each in its part's colour, a space in the
    # colour before it
    inks, pieces = iter([ink for text, ink in said for char in text if not char.isspace()]), []
    for part in terminal.wrap("".join(text for text, _ in said), room):
        runs = [["dim", ""]]
        for char in part:
            ink = runs[-1][0] if char.isspace() else next(inks, "dim")
            runs += [[ink, ""]] * (runs[-1][0] != ink)
            runs[-1][1] += char
        pieces.append("  " + "".join(terminal.styled(text, ink) for ink, text in runs))
    return pieces


# Each mark a page's value may lead with, as UTF-8 draws it and as ASCII does.
MARKS = {*motion.HALF, "#", "-", "*", "."}


def page_body(rows, at=None, moves=None, room=None):
    """The lines of a page `c` opens and the row each is, {line: (row, cells)}: of `rows`,
    (row, label, value) each, its label and then its value, lined up past the widest label
    beside a value as `c`'s own rows are, or with no label indented under the row above it, as
    a choice of a list opened there is and `add a subscription`'s are, or as a line of that
    row's own, lit with it but never marked; `room` wide.  A value is
    text, or parts: (text, kind) each -- or (text, kind, cell), its columns one of the line's
    cells, as matrix_key reads them -- a space apart, or a list of (text, kind) kept whole as one
    unit with a two-space gutter after it, wrapped at a word under itself as `c`'s
    own values are, never cut: one with a word too wide beside its label folds under it,
    indented as a choice, and so does one with a cell, kept whole, as `◂ 300 ▸` steps; `at` is
    the row lit, on the selection unless its cell is what is lit, and `moves` is handed each
    mark leading a value (`■`, `□`, `●`, `○`) as config_body hands its own; the words after a
    mark leading a value (MARKS) wrap beside it, never leaving it alone on its line."""
    room = terminal.layout_width() if room is None else room
    # a label may be a name read from a file, a provider's or a plan kept, holding a line break;
    # its spacing kept, as two names may differ only in it
    rows = [(row, label if label is None else terminal.plain(label, spaced=True), value)
            for row, label, value in rows]
    wide = max((terminal.cells(label) for _, label, value in rows if label is not None and value),
               default=0)
    lines, places = [], {}
    for row, label, value in rows:
        begins = row not in (placed for placed, _ in places.values())   # its first line: `›`
        # a label beside a value is never wider than `wide`, so padding it keeps its colour
        lead = "    " if label is None else f"  {label}{' ' * (wide - terminal.cells(label))}  "
        # the room beside the padded label, none or less where the widest label fills the line
        left, wrapped, used = room - terminal.cells(lead), [[]], 0
        parts, folded = [(value, None)] if isinstance(value, str) else value, False
        mark = (value[0] if not isinstance(value, str) and value
                and isinstance(value[0], tuple) and value[0][0] in MARKS else None)
        hang = terminal.cells(mark[0]) + 1 if mark else 0       # its width, and the space after
        # what never parts across lines: each word, a mark-and-word list, and a value with a cell
        # whole, so an arrow stays beside what it steps
        celled = any(isinstance(part, tuple) and len(part) > 2 for part in parts)
        # such a row is still the row around its cells, on every line of it (terminal.under)
        around = [(1, room, None)] if celled else []
        whole = ([" ".join(text for text, *_ in parts)] if celled
                 else [word for part in parts for word in (
                     ["".join(text for text, _ in part)] if isinstance(part, list)
                     else part[0].split())])
        if label is not None and any(terminal.cells(word) > left - hang for word in whole):
            # too wide beside the label: the value folds under it, never cut in a word, and so
            # does a label too wide for its line, wrapped at its words
            for number, part in enumerate(terminal.wrap(label, room - 2, spaced=True)):
                places[len(lines)] = (row, around)
                lines.append(terminal.highlight(f"  {part}", number == 0, band=not celled)
                             if row == at else f"  {part}")
            lead, left, folded = "    ", max(1, room - 4), True
        if mark and mark[0] in motion.HALF and moves is not None:
            moves.append((len(lines), ("mark", row), mark[0], motion.toggled(
                mark[0], 3, mark[1], row == at, terminal.cells(lead))))
        if mark:                      # the lead's, as its frames write it: its words hang beside it
            lead = lead[:-1] + terminal.toggle(mark[0], 3, mark[1])
            left, parts = left - hang, parts[1:]
        indent, gap = terminal.cells(lead), 0
        for part in parts:
            if isinstance(part, list):
                piece = "".join(terminal.styled(text, kind) if kind else text
                                for text, kind in part)
                span = terminal.cells(piece)
                if used and used + gap + span > left:
                    wrapped, used, gap = [*wrapped, []], 0, 0
                wrapped[-1].append((" " * gap + piece, []))
                used, gap = used + gap + span, 2
                continue
            text, kind, *cell = part
            for piece in terminal.wrap(text, left):
                span = terminal.cells(piece)
                if used and used + gap + span > left:
                    wrapped, used, gap = [*wrapped, []], 0, 0
                used += gap + span
                first = indent + used - span + 1
                wrapped[-1].append((" " * gap + (terminal.styled(piece, kind) if kind else piece),
                                    [(first, indent + used, *cell)] if cell else []))
                gap = 1
        for number, parts in enumerate(wrapped):
            line = ((lead if number == 0 else " " * indent)
                    + "".join(piece for piece, _ in parts)).rstrip()
            places[len(lines)] = (row, [*(spot for _, cells in parts for spot in cells), *around])
            lines.append(terminal.highlight(line, number == 0 and not folded and begins,
                                            band=not celled) if row == at else line)
    return lines, places


class New(str):
    """A `config_page` field's return where its save changed the setting it edits."""


@terminal.clicks_its_own
def config_page(name, page, move=True):
    """`config · <name>`, a page `c` opens: `page()` gives its rows -- (label, value, act) each,
    or with a note of the row's own after, said instead of the page's while the row is pointed,
    and lines of its own after that, drawn under the rows, ↓ and ↑ paging them as a tall row's
    and keeping a row lit when the pointer leaves them (`terminal.keep_lit`)
    -- and the note under them, asked again for every draw, drawn as page_body draws them and
    read with `c`'s keys until Esc, the key line saying what the arrows `move` (terminal.keys).
    It comes up as `c` does as it opens, its name writing itself out in the header
    (motion.Clock), and a mark leading a value fills or empties as it flips (motion.toggled),
    after the row a press flipped it on, or the arrow one stepped a value through, or the row
    whose act's word Enter did, saying and drawing nothing, blinks (blink); one gone back to
    from a list or a field is drawn as it is, blinking the field's row once drawn again where it
    returned `New`; a row gone alone fades out where it stood (`fade_placed`) and one arriving
    alone comes up where it lands, by itself (`alone`, `motion.fading`), any other row change
    landing at once.  A page whose rows are all gone closes, returning what was last said under
    them.

    A row's act is None for a row that only shows; a mark, ("mark", flip), Space or a click
    flipping it; a step, ("step", near, take), ← and → calling `take(near(-1))` and
    `take(near(1))`, nothing where `near` gives None, an
    end, and the lit row's value drawn `◂ value ▸`, each arrow where it moves; a list,
    (choices, several), Enter or a click opening it under the row, coming up there
    (motion.fading), the highlight on the first choice marked; or a field, Enter or a click
    calling it with `draw` -- `(field, word)` naming `word` on the key line instead of `open` --
    which draws the page with lines under the row and returns the screen row of the first, as
    terminal.field takes it.  `choices()` gives (value, pick, mark, what it is) each, asked as the
    list opens and again after each pick, so a reading that moves underneath never moves the
    highlight onto another choice.
    `mark` is a mark's state, Space or a click calling `pick()` and the list staying open,
    Enter closing it, first picking the highlighted choice unless `several`, the choice's line
    blinking after a pick that said and drew nothing, unless it was the one marked in a list of
    a single pick; or an act's word,
    Enter or a click calling `pick()`, "" doing nothing.  Esc closes the list, as does a draw
    whose `page()` read config.toml again (_reread).  What a call
    returns is said under the rows, over the note, until the next key.  A row with no label is
    drawn indented under the one above (page_body)."""
    with _HubWake() as hub:
        return _config_page(name, page, move, hub)


def _config_page(name, page, move, hub):
    """config_page's page, drawn again, its rows asked anew, on `hub`'s word."""
    here, top, said, opened, title, pointed = ("row", 0), 0, "", None, f"config · {name}", None
    flash = None                      # row identity (`who`) whose field just saved a new value
    rows, listed, placed = [], [], {}  # the page and open list's choices, and the last draw's spots
    sized = None                       # the key line the page's room is sized by (matrix_key)
    clock = motion.Clock(page=True)   # it comes up as `c` does, and its marks move as `c`'s

    def kind(act):                    # a mark's or a step's word, else None
        return act[0] if isinstance(act, tuple) and isinstance(act[0], str) else None

    def does(row):                    # what Space and Enter do on `row` (terminal.keys)
        if len(row) == 3:
            mark = listed[row[2]][2]
            return ((None, mark) if isinstance(mark, str)
                    else ("mark", "close" if opened[2] else "pick"))
        act = rows[row[1]][2]
        if act is None or kind(act) == "step":
            return None, None
        if kind(act) == "mark":
            return "mark", None
        return None, act[1] if isinstance(act, tuple) and isinstance(act[1], str) else "open"

    def stepping(value, near):        # a lit step's value, an arrow each side it moves to
        left, right = ("◂", "▸") if terminal.utf8() else ("<", ">")
        first, *rest = [(value, None)] if isinstance(value, str) else value
        return [*([(left, "dim", "left")] if near(-1) is not None else []), first,
                *([(right, "dim", "right")] if near(1) is not None else []), *rest]
    # Each row as each draw knows it again: its identity (its label, or the key of a `(shown, key)`
    # pair where the visible label can change across draws or another row shows it too, as a
    # machine ak uses may a stand-in's name), and how many rows above share it, as two harnesses
    # the name their manifests give: not what it does, which may change under it.
    def shown(label):
        return label[0] if isinstance(label, tuple) else label

    def who(rows):
        keys = [label[1] if isinstance(label, tuple) else label for label, *_ in rows]
        return [(key, keys[:number].count(key)) for number, key in enumerate(keys)]

    def found(now, row, number):      # `row` (who) on rows `now`, else the one at `number` or last
        return next((at for at, each in enumerate(now) if each == row),
                    max(0, min(number, len(now) - 1)))

    def seen(rows):                   # each row as drawn, minus its act: a changed survivor lands
        return [(identity, shown(label), value, *rest)
                for identity, (label, value, _, *rest) in zip(who(rows), rows)]

    while True:
        prev, was_seen = who(rows), seen(rows)
        was = prev[here[1]] if rows else None
        reading = _held[0]
        rows, note = page()
        if _held[0] is not reading:   # config.toml read again (_reread): a list of the read before
            opened = None             # closes, its marks and picks with it
        now, now_seen = who(rows), seen(rows)
        if prev and now != prev:      # a row gone alone fades out, one arriving alone comes up;
            if gone := alone(now_seen, was_seen):
                fade_placed(clock, placed, ("row", was_seen.index(gone)))
            clock.forget()            # any other change lands at once, what moved at rest
            if came := alone(was_seen, now_seen):
                clock.touch(("came", came[0]))
        if not rows:                  # every row gone, as a stand-in's page's may go
            return said
        # The owner, 1 Dec 2026: "right now the option exist ont he limits page to not have any of
        # the limits selcted, thent he page is just empty. I want always one to be selected."
        # The lines under the rows are the lit row's, so a page whose rows carry any keeps one lit.
        terminal.keep_lit(any(len(row) > 4 and row[4] for row in rows))
        if not opened:                # a pick removed the last row: the highlight on the new last
            here = ("row", found(now, was, here[1]))
        drawn = [(("row", number), shown(label),
                  stepping(value, act[1]) if kind(act) == "step" and here == ("row", number)
                  and not terminal.away() else value)
                 for number, (label, value, act, *_) in enumerate(rows)]
        # the pointed row's own note and lines, while a row is lit
        note, under = ((*rows[here[1]][3:], ())[:2] if len(rows[here[1]]) > 3
                       and not terminal.away() else (note, ()))
        names = {("row", number): row for number, row in enumerate(now)}
        if opened:
            drawn[opened[0] + 1:opened[0] + 1] = [(("row", opened[0], number), None, value)
                                                  for number, (value, *_) in enumerate(listed)]
            names |= {("row", opened[0], number): what for number, (*_, what) in enumerate(listed)}
        terminal.rows_are({**names, None: names[here]})     # the key line's act on the one lit
        # with a list open its choices are what the keys move through, else the rows
        ids = [row for row, _, _ in drawn if (len(row) == 3) == bool(opened)]
        moves = []
        body, places = page_body(drawn, None if terminal.away() else here, moves)
        # an open list comes up under its row as the line under the menu's highlighted row does
        moves += [(line, ("opened",), opened[0], motion.fading(body[line]))
                  for line, (row, _) in places.items() if len(row) == 3]
        # a click on what a mark's line draws acts as Space does (matrix_key's `marks`); a row
        # with no act takes no pointer or click (a cell over no column keeps it the row's for
        # paging while terminal.under reads it as nothing)
        places = {line: (row, [(1, terminal.layout_width(), 0)] if does(row)[0]
                         else cells if does(row)[1] or len(row) == 2 and kind(rows[row[1]][2]) == "step"
                         else [(1, 0, None)])
                  for line, (row, cells) in places.items()}
        # the pointed row's lines under the rows, its own: ↓ and ↑ turn their pages before they
        # leave it, as a tall row's (matrix_key), from the row each time the pointer comes to it
        top = min(top, next(line for line, (row, _) in places.items() if row[:2] == here[:2])
                  ) if here[1] != pointed else top
        places.update((len(body) + number, (here[:2], [(1, terminal.layout_width(), None)]))
                      for number in range(len(under)))
        body, pointed = [*body, *under], here[1]
        moves += [(line, ("came", now[row[1]]), None, motion.fading(body[line]))
                  for line, (row, _) in places.items() if len(row) == 2]
        space, enter = does(here)
        below = note_lines("\n".join(filter(None, (said, note))))
        keys = terminal.keys("esc back", space=space, enter=enter, move=move)
        # the room the key line left as the keys last had the highlight: one the pointer moves,
        # its key line wrapping onto the frame's spare line, moves no row under the pointer
        sized = keys if terminal.pointer() is None and not terminal.away() else sized
        flashing, flash = ((here,) if flash is not None and not opened and now[here[1]] == flash
                           else None), None
        if opened:                    # a list is over the page: never fade rows under it
            placed.clear()
        act, moved, _, top = matrix_key(title, body, places, ids, here, top, "", keys, marks=1,
                                        clock=clock, moves=moves, under=below, room_keys=sized,
                                        flash=flashing, placed=None if opened else placed,
                                        wake=hub.fd)
        # a row arriving off the page is not kept to come up late on a later draw (a resize)
        if clock.up is not None:
            clock.touched = {key: since for key, since in clock.touched.items()
                             if key[0] != "came" or since < math.inf}
        # the pointer on a row off-list, unless it clicked it, which closes an open list
        here = moved if moved in ids or act in ("enter", "space") else here
        opened = opened if len(here) == 3 else None
        if act is None:
            hub.drain()               # the warm server's word, if one woke it, taken
            continue                  # a resize or the pointer: drawn again
        said, (space, enter) = "", does(here)
        if act == "back":
            if not opened:
                return
            here, opened = ("row", opened[0]), None
        elif (act in ("left", "right") and len(here) == 2 and kind(rows[here[1]][2]) == "step"
              and not terminal.unseen()):      # unseen, it only brings the highlight back
            _, near, take = rows[here[1]][2]
            value = near(1 if act == "right" else -1)
            said = "" if value is None else take(value) or ""
            if value is not None and not said:      # on the arrow it went through
                blink(held_cells(places, here, act))
        elif not (act == "space" and space or act == "enter" and enter):
            continue
        elif len(here) == 3:
            mark, up = listed[here[2]][2], terminal.on_screen()
            if act == "space" or enter != "close":
                said = listed[here[2]][1]() or ""
                # its mark moved by what it was as drawn, the list not asked again for it: one of
                # several flips, one of a single pick becomes it unless it was; a pick that said
                # or drew something (a wait, a sign-in) blinks nothing
                if (mark is False or mark is True and opened[2]) and not said \
                        and terminal.on_screen() == up:
                    blink(held_cells(places, here))
            if act == "enter" and space:
                here, opened = here[:2], None
            else:
                listed = opened[1]()
                # a login's list asked again can be shorter: the highlight stays on a choice
                here = (*here[:2], min(here[2], max(0, len(listed) - 1)))
        elif act == "space":                        # a mark of the page's own
            said = rows[here[1]][2][1]() or ""
            if not said:                            # its every line, as wide as it was drawn
                blink(held_cells(places, here))
        elif isinstance(rows[here[1]][2], tuple) and isinstance(rows[here[1]][2][1], bool):
            opened = (here[1], *rows[here[1]][2])
            clock.forget()            # what it asks may draw a screen: the page back is up
            listed = opened[1]()
            clock.touch(("opened",))  # news: the list comes up
            here = (*here, next((number for number, (_, _, mark, _) in enumerate(listed)
                                 if mark is True), 0))
        else:
            # typed in, the arrows move nothing: Enter saves what was typed
            opened, at = None, here[1]
            field_row = who(rows)[at]
            clock.forget()            # drawn off the clock: the page back is drawn as it is
            keys = terminal.keys("esc back", enter="save", move=False)

            def draw(lines):          # the page of matrix_key's height that holds the lines
                nonlocal rows, here   # rows drawn behind the field are already up at rest
                rows, note = page()     # read again (_reread), its row found as the highlight
                here = ("row", found(who(rows), field_row, here[1]))
                body, places = page_body([(("row", number), shown(label), value)
                                          for number, (label, value, *_) in enumerate(rows)])
                # under the row's last line, a value that wrapped included; on top where the
                # page has none, its machine removed while the field is open
                end = 1 + max((line for line, (row, _) in places.items() if row == here),
                              default=-1)
                body[end:end], said = lines, note_lines(note)
                first, room = matrix_page(body, {end: ("lines", [])}, "lines", top, said, keys)
                terminal.frame(title, [*body[first:first + room], *said], keys)
                return 3 + end - first
            worded, up = isinstance(rows[at][2], tuple), terminal.on_screen()
            said = (rows[at][2][0] if worded else rows[at][2])(draw)
            if isinstance(said, New):
                flash = field_row
            said = said or ""
            # an act of a word that said and drew nothing did it: every such act draws or
            # says what keeps it from its word
            if worded and not said and not flash and terminal.on_screen() == up:
                blink(held_cells(places, here))


# What `Models` and `Weekly audit` say under their rows.
TICKS_NOTE = "Space on a model under its harness takes it in or out of the config."
AUDIT_NOTE = "Once a week ak opens a seat named audit with the week's largest loss."


def models_page(cfg, keyboard, lists=None):
    config_page("models", (lists or model_lists(cfg, keyboard))[0])


def model_lists(cfg, keyboard):
    """`Models`: a row per harness that stands on `c` (config.model_harnesses),
    opening `■` each model the config runs there and `□` only the newest release of each line its
    catalog offers (_offered), or for a harness that logs in to providers
    (config.provider_hosts) each newest it runs now, then each of the config's providers it lists
    with no login.  Space
    takes one out (remove_model), the last model kept, or in: one taken out here as it was, its
    provider's table as the page read it; any other named from its label (config.short_name), at
    its harness's first model's effort, else `high`, as near as it goes (_nearest), under that
    model's provider, else one shipped to run there, or the one it is listed under, taken in
    as `add a subscription` takes it (config.take_in).  Enter on a provider logs in to it on
    `keyboard`'s terminal, and its models are listed.  Saved at once."""
    full, empty = ("■", "□") if terminal.utf8() else ("#", "-")
    tables = gone = ran = None
    stands = ()

    def keep(read):
        """What the page keeps of `read`, the config it holds, while it holds it, so a model
        taken out here keeps its row and comes back as it was: read again (_reread), the new
        read's, what it took out of the old forgotten."""
        nonlocal cfg, tables, gone, ran
        cfg, tables = read, copy.deepcopy(read["providers"])
        gone = {}             # (harness, model id): [(name, entry)] each taken out here
        # harness: {id: name} each model it ran as its list was read here, or taken out here:
        # one its catalog does not list keeps a row of its own while the page is open, taken out
        # here or not, and one taken in or out here that a login leaves out of the listing read
        # again
        ran = {}
    keep(cfg)

    def harnesses(stood=None):      # those that stood behind which in the page's last draw
        nonlocal stands
        # a free login gone with a model taken out here is there still: Space brings both back
        back = {entry["provider"]: {} for was in gone.values() for _, entry in was
                if tables.get(entry["provider"], {}).get("mode") == "free"}
        stands = config.model_harnesses({**cfg, "providers": {**back, **cfg["providers"]}},
                                        stands if stood is None else stood)
        return stands
    harnesses()

    def on(harness, model=None):      # the names the config runs on that harness, `model`'s
        return [name for name in config.offered(cfg) if cfg["models"][name]["harness"] == harness
                and model in (None, cfg["models"][name]["model"])]

    def tick(harness, model, row=None):     # `row`: the provider it is listed under
        key, names, before = (harness, model["id"]), on(harness, model["id"]), copy.deepcopy(cfg)
        if names and len(names) == len(config.offered(cfg)):
            return "the config needs one model"
        if names:
            try:
                config.remove_model(cfg, *names)
            except config.Error as exc:
                return str(exc)
            gone[key] = [(name, before["models"][name]) for name in names]
            if model.get("older"):
                ran[harness].pop(model["id"], None)
            else:
                ran[harness][model["id"]] = model["label"]
            return _saved(cfg, cfg, before)
        first = next((cfg["models"][name] for name in on(harness)), {})
        if key in gone:
            entries = gone[key]
        else:
            effort = _nearest(first.get("effort", "high"), model["efforts"])
            providers = ([row[0]] if row else
                         config.remembered_providers(cfg, harness, model["id"])
                         or [first.get("provider", stands[harness])])
            entries = []
            for provider in providers:
                entry = config.model_entry(harness, model["id"], model["label"],
                                           effort=effort, provider=provider)
                entries.append((config.short_name(cfg, model["label"], entry), entry))
                if row:
                    config.take_in(cfg, entry, row)
                    tables.setdefault(row[0], copy.deepcopy(cfg["providers"][row[0]]))
        config.bring_in(cfg, dict(entries), stands)
        for _, entry in entries:
            cfg["providers"].setdefault(entry["provider"], copy.deepcopy(
                tables.get(entry["provider"], {"mode": "free"})))
        return _saved(cfg, cfg, before)

    def listing(harness, got=None):     # what its row opens onto: (model, the provider it is
        said, catalog = "", []  # listed under) each, (None, one to log in), catalog, note
        ran.setdefault(harness, {}).update((cfg["models"][name]["model"],
                                            config.model_name(cfg, name)) for name in on(harness))
        try:
            if harness not in config.provider_hosts():
                rows = [(model, None) for model in _offered(
                    harness, "config · models", cfg=cfg, extras=ran[harness], seen=catalog,
                    listed=got and got[0])]
            else:
                listed = got[1] or [] if got else waited(
                    lambda: config.listed_providers(harness), "config · models",
                    doing=f"asking {config.provider_hosts()[harness]} which providers it has")
                by = {row[0]: row for row in listed}
                ready = {*cfg["providers"], harness} if got and got[1] is None else {
                    provider for provider, _, mode, _ in listed if mode}
                rows = [(model, by.get(provider) if "/" in model["id"]
                         and (provider := model["id"].partition("/")[0]) in ready else None)
                        for model in _offered(harness, "config · models", cfg=cfg,
                                              extras=ran[harness], seen=catalog,
                                              listed=got and got[0])
                        if model["id"] in ran[harness]
                        or ("/" in model["id"] and model["id"].partition("/")[0] in ready)]
                rows += [(None, by[provider]) for provider, _, mode, _ in listed
                         if not mode and provider in cfg["providers"]]
        except config.Error as exc:     # what the config runs there comes out with no listing
            rows, said = [], f"config: {exc}"
        except Back:
            rows, said = [], "not read: esc and open it again"
        ids = {model["id"] for model, _ in rows if model}
        if any(model not in ids for model in ran[harness]):
            rows += [(model, None) for model in _newest_models([], extras={
                model: label for model, label in ran[harness].items() if model not in ids})]
        return rows, catalog, said

    def log_in(harness, row, got):
        said = _adapter_verbs(keyboard, harness, ("login",), row[1], provider=row[0], cfg=cfg)
        if said is _CANCELLED:
            return ""
        if not said:
            config.forget_catalog(harness)       # its models are listed now
            got.clear()
        return said

    def ticks(harness):       # the list a harness's row opens
        got = []

        def choices():
            if not got:
                got.append(listing(harness))
            rows, catalog, said = got[0]
            newer = marked_releases(cfg, harness, catalog)
            shown = []
            for model, row in rows:
                if model is None:
                    shown.append(([(row[1], None), (_logs_in(row[3]), "dim")],
                                  lambda row=row: log_in(harness, row, got), "log in", row[0]))
                    continue
                marked = bool(on(harness, model["id"]))
                if marked or not model.get("older"):
                    parts = [(full, "accent") if marked else (empty, "dim"), (model["label"], None)]
                    if release := newer.get(model["id"]):
                        parts.append((f"newer: {release[1]}", "muted"))
                    shown.append((parts, lambda model=model, row=row: tick(harness, model, row),
                                  marked, model["id"]))
            note = said or ("" if shown else
                            "no model to offer" if catalog else "its catalog lists no model")
            return shown + ([([(note, "dim")], lambda: "", "", None)] if note else [])
        return choices, True

    def page():
        if (read := _reread(cfg)) is not cfg:
            keep(read)
        return [(config.harness_name(harness), ", ".join(config.model_name(cfg, name)
                                                   for name in on(harness)) or "none",
                 ticks(harness)) for harness in harnesses()], TICKS_NOTE

    def listed(harness, got):    # the press uses the same catalog and provider rows as the draw
        found = {("listed", model["id"]) if model else ("login", row[0]): (model, row)
                 for model, row in listing(harness, got)[0]
                 if not model or on(harness, model["id"]) or not model.get("older")}
        names = [model["label"] for model, _ in found.values() if model]
        rows, marks = [], effort_row.MARKS[not terminal.utf8()]
        for (kind, key), (model, row) in found.items():
            name, kept = (model["label"], bool(on(harness, key))) if model else (row[1], False)
            end = f"  {key}" * (names.count(name) > 1) if model else f"  {_logs_in(row[3])}"
            if not terminal.utf8():     # one cell a letter there, as the box counts them
                name = name.encode("ascii", "backslashreplace").decode()
            name = terminal.cut(name, terminal.layout_width() - 5 - terminal.cells(end)) + end
            rows.append(((kind, key), marks[not kept] if model else "", name.strip(), kept))

        def press(identity):
            model, row = found[identity]
            host = model and got[1] is None and config.provider_hosts().get(harness)
            if host and not on(harness, identity[1]) and (harness, identity[1]) not in gone:
                return f"{host} has not said which providers it has"
            return tick(harness, model, row) if model else log_in(harness, row, [])
        return rows, press
    return page, listed, harnesses


def config_discord():
    """`Discord`: who a card mentions and the webhook it goes to, a row each (config_page),
    each typed anew under its row (discord_secret)."""
    def page():
        who, hook = channels.discord_shown()
        return [("Mention", who or "nobody", lambda draw: discord_secret(
                    draw, "discord_user_id", "your Discord user id")),
                ("Webhook", hook or "not connected", lambda draw: discord_secret(
                    draw, "discord_webhook", "your channel's webhook URL"))], ""
    config_page("discord", page)


def discord_secret(draw, name, hint):
    """One of `Discord`'s secrets typed under its row (terminal.field) and written the way
    install.sh writes it; Enter with nothing typed, or Esc, keeps what is there, and a user id
    that is not digits is refused.  What to say under the rows, `New` where what it wrote
    differs from the secret as the field opened on it, or ""."""
    # the person's change is from what they opened on: install.sh may write it meanwhile
    was = channels.saved_secret(name)
    value = terminal.field("    ", hint, around=lambda line: draw([line]))
    value = "" if value is None or terminal.is_esc(value) else value.strip()
    if not value:
        return ""
    if name == "discord_user_id" and not re.fullmatch(r"[0-9]+", value):
        return "a user id is only digits: Discord's Copy User ID gives it"
    try:
        config.ensure_dirs()
        path = config.SECRETS / name
        path.write_text(value + "\n")
        os.chmod(path, 0o600)
    except OSError as exc:
        return f"discord: {exc}"
    return "" if value == was else New()


def audit_value(cfg):
    """`Weekly audit`'s value: on or off, and who orchestrates, executes and reviews it, under
    the matrix's own column words, each model by its full name, `on · orchestrates Opus 5.5 · builds
    Opus 5.5, 6 Astra · reviews 6 Astra`; a setting the config cannot read is shown as
    the error that says why."""
    try:
        setting = config.audit(cfg)
    except config.Error as exc:
        return str(exc)
    heads = orch.ROLE_HEADS
    return " · ".join(("on" if setting["on"] else "off",
                       f"{heads[0]} {config.model_name(cfg, setting['orchestrator'])}",
                       f"{heads[1]} " + (audit_names(cfg, setting["workers"]) or "nobody"),
                       f"{heads[2]} " + audit_names(cfg, setting["reviewers"])))


def audit_names(cfg, names):
    """The models `names` are, by their full names, as `Weekly audit` shows a role's."""
    return ", ".join(config.model_name(cfg, name) for name in names)


def setting(cfg, page, table, read):
    """What `c`'s page `page` shows of `[table]` in config.toml and how it writes it, as `read`
    (config.audit, money.currency) takes the table: the setting, else the
    one left once each key `read` cannot take on its own is dropped, so the first change mends a
    table nothing reads, and one that is not a table keeps nothing; why `read` takes none, or "";
    and `write(key, value)`, which sets `key` to `value`, or takes it out for None, and each key
    of `more`, beside the keys kept and saves it, `cfg` with it (_saved), once `read` takes it,
    else writes nothing and returns why, else ""."""
    held, kept = cfg.get(table), {}
    for key, value in held.items() if isinstance(held, dict) else ():
        try:
            read({**cfg, table: {key: value}})
        except config.Error:
            continue
        kept[key] = value

    def write(key, value, **more):
        changed = {**kept, **more, key: value}
        if value is None:
            del changed[key]
        try:
            read({**cfg, table: changed})
        except config.Error as exc:
            return f"{page}: {exc}"
        before = copy.deepcopy(cfg)
        if changed:
            cfg[table] = changed
        else:
            cfg.pop(table, None)
        return _saved(cfg, cfg, before)
    try:
        return read(cfg), "", write
    except config.Error as exc:
        return read({**cfg, table: kept}), str(exc), write


def on_value(on):
    """A switch's value: its mark, then `on` or `off`."""
    mark = (("●", "○") if terminal.utf8() else ("*", "."))[not on]
    return [(mark, "accent"), ("on", None)] if on else [(mark, "dim"), ("off", None)]


def on_row(held, write):
    """A page's `On` row, its setting's `on`, Space turning it the other way at once (write)."""
    return "On", on_value(held["on"]), ("mark", lambda: write("on", not held["on"]))


def config_audit(cfg):
    """`Weekly audit`: whether it runs and the models its seat takes, a row each (config_page),
    each change written to `[audit]` in config.toml at once (setting).  Space on `On` turns it
    the other way (on_row); Enter on `Orchestrator` opens every model under it, `●` the one it
    is, Space moving the ● and Enter taking the highlighted one; on `Builds` and `Reviews` every
    model `■` in that role or `□` not, Space taking one in or out."""
    on, off, full, empty = ("●", "○", "■", "□") if terminal.utf8() else ("*", ".", "#", "-")

    def shown():
        return setting(cfg, "weekly audit", "audit", config.audit)

    def models(key):          # the list a role's row opens
        one = key == "orchestrator"

        def choices():
            held, _, write = shown()
            held = [held[key]] if one else held[key]
            return [([(on if one else full, "accent") if name in held
                      else (off if one else empty, "dim"), (config.model_name(cfg, name), None)],
                     lambda name=name: write(key, name if one else [
                         other for other in held if other != name] if name in held
                         else [*held, name]),
                     name in held, name)
                    for name in config.offered(cfg)]
        return choices, not one

    def page():
        nonlocal cfg
        cfg = _reread(cfg)
        held, why, write = shown()
        return [on_row(held, write),
                ("Orchestrator", config.model_name(cfg, held["orchestrator"]),
                 models("orchestrator")),
                ("Builds", audit_names(cfg, held["workers"]) or "nobody", models("workers")),
                ("Reviews", audit_names(cfg, held["reviewers"]), models("reviewers"))], \
            "\n".join(filter(None, (why, AUDIT_NOTE)))
    config_page("weekly audit", page)


# What each currency `[money] currency` may name (money.TABLES) is called.
CURRENCY_NAMES = {"USD": "US dollars", "EUR": "euros", "GBP": "pounds"}


def price_field(cfg, provider, plan, draw, most):
    """Type what `provider`'s `plan` costs a month in its own cell, `most` wide, `draw`ing the page
    around it, and save it to `[money.paid.<currency>.<provider>]` (`New()` on change).  It opens
    on the price as it is, which Enter leaves; emptied, it goes back to the list price, shown dim.
    A currency typed with it, `$200` or `180 €`, becomes the one of every price."""
    code, (_, _, write) = money.currency(cfg), setting(cfg, "money", "money", money.currency)
    now, usual = ("" if cost is None else usage.amount("", cost).replace(",", "") for cost in (
        money.price(cfg, provider, plan, code, yours) for yours in (True, False)))
    typed = terminal.field("", usual, draw, tabs=True, text=now, most=most)
    if typed in (None, now) or terminal.is_esc(typed):
        return ""
    named, typed = usage.amount_typed(typed)
    value = money.parse(typed) if typed else None
    if (named or typed) and value is None:
        return "a price is a number like 180 or 180.50"
    moved, code = {"currency": named} if named not in (None, code) else {}, named or code
    held = cfg.get("money", {}).get("paid") if isinstance(cfg.get("money"), dict) else None
    if value is None:
        if money.typed(cfg, provider, plan, code) is None:
            return ""
        updated = copy.deepcopy(held)
        del updated[code][provider][plan]
        if not updated[code][provider]:
            del updated[code][provider]
        if not updated[code]:
            del updated[code]
        return write("paid", updated or None) or New()
    if held is not None and not isinstance(held, dict):
        return "money: [money.paid] must be a table"
    updated = copy.deepcopy(held) if isinstance(held, dict) else {}
    table = updated
    for depth, key in enumerate((code, provider)):
        if key in table and not isinstance(table[key], dict):
            where = ".".join(("money", "paid", *(code, provider)[:depth + 1]))
            return f"money: [{where}] must be a table"
        table = table.setdefault(key, {})
    if isinstance(table.get(plan), dict):
        return f"money: [money.paid.{code}.{provider}] {plan} is a table"
    same = not moved and money.typed(cfg, provider, plan, code) == value
    table[plan] = value
    return write("paid", updated, **moved) or ("" if same else New())


def machines_value():
    """`Machines`' count, with no probe; it loads config.toml as it is now, so one that will not
    load is shown as the error that says why, `c` drawn over it while it goes on with the config
    it read last."""
    try:
        config.load()
        count = len(machines.known())
    except config.Error as exc:
        return str(exc)
    return f"{count} machine{'' if count == 1 else 's'}"


def machine_value(machine, stand_in=None):
    """What the tick last found, then `stand_in`, its words as the stand-in where it is one;
    another machine on battery or with a closed lid takes no work now (machines.helpers), its row
    ending `on battery · no work until on power` or `lid closed · no work until open`."""
    here, said = machine.name == machines.HERE, machine.said
    also = [stand_in] if stand_in else []
    words = ["home" if here else machine.kind]
    if said:
        total, free = said["memory_mb"], said["free_mb"]
        words += [f"{said['cores']} cores · {machines._gb(total)}"]
    if machine.checks and not machine.checks[-1][1]:
        since = machine.checks[-1][0]
        for at, answered in reversed(machine.checks):
            if answered:
                break
            since = at
        words += [f"not answering since {machines._when(since)}"]
    elif said:
        busy = min(100, max(0, round(100 * said["load"] / max(1, said["cores"]))))
        used = machines._gb(total - free).removesuffix(" GB")
        words += [f"{busy}% busy · {used} of {machines._gb(total)} used"]
        if not here and machines.on_battery(said):
            return " · ".join([*words, *also, "on battery · no work until on power"])
        if not here and machines.lid_closed(said):
            return " · ".join([*words, *also, "lid closed · no work until open"])
    else:
        words += ["never answered"]
    return " · ".join([*words, *also])


def stand_in_value(age, takes, own=True):
    """A machine that copies this one, from its record (standby.copies): its copy's age, or why
    that cannot be said, and on a row of its `own` whether it takes over and home goes back to
    it: on a listed machine's row, `this one` and `it` would read as that machine."""
    return " · ".join(["stand-in", f"copy {age}" if takes else age,
                       *["takes over when this one stops"] * (own and takes in standby.OVER),
                       *["home goes back to it once it is steady"] * (own and takes == "back")])


def machine_hours(name, series=None):
    """`name`'s last 24 hours of processors (machines.hours) as 24 marks (`▁`–`█`, 1 or more full,
    `·` with no reading) and what those 24 hours ran short of, or `no readings yet` when none of
    the 24 has one."""
    series = machines.hours(name, time.time(), 24) if series is None else series
    if not any(hour.processors is not None for hour in series):
        return "no readings yet"
    marks, empty = ("▁▂▃▄▅▆▇█", "·") if terminal.utf8() else ("_,-:=+*#", ".")
    bars = "".join(empty if h.processors is None
                   else marks[7 if h.processors >= 1 else min(6, max(0, round(8 * h.processors) - 1))]
                   for h in series)
    short = [f"short of {what} in {n} of {len(series)} hours"
             for what in ("processors", "memory")
             if (n := sum(what in hour.short_of for hour in series))]
    return f"{bars} {' · '.join(short) if short else 'never short'}"


def machine_short_first(series):
    """What `series` (168 hours from machines.hours) ran short of first, over the hours with a reading."""
    seen = sum(hour.processors is not None for hour in series)
    if not seen:
        return "no readings yet"
    unit = f"{seen} hour{'' if seen == 1 else 's'}"
    counts = sorted(((w, n) for w in ("processors", "memory")
                     if (n := sum(w in h.short_of for h in series))), key=lambda x: -x[1])
    if not counts:
        return f"nothing in {unit}"
    (top, n), *rest = counts
    return " · ".join((f"{top} in {n} of {unit}", *(f"{w} in {k}" for w, k in rest)))


def _typical(seconds):
    """A length of time on a screen: `69 s` below two minutes,
    `4 min` or `4.2 min` below an hour, `1.5 h` from an hour."""
    seconds = max(0.0, seconds)
    if seconds < 119.5:
        return f"{round(seconds)} s"
    if seconds < 3597:
        return f"{seconds / 60:.1f}".removesuffix(".0") + " min"
    return f"{seconds / 3600:.1f}".removesuffix(".0") + " h"


def machine_work(name, now):
    """`name`'s builds and reviews and test pieces of the last 7 days (history.machine_work),
    each half `<n> <what>, typically <length>` (the length left off when none is known) or
    `no <what>`, joined by ` · `."""
    who = history.machine_name(None if name == machines.HERE else name)
    work = history.machine_work(now - carried.DAYS * 86400, now).get(who, {})

    def half(key, one, many, none):
        count, med = work.get(key, (0, None))
        if not count:
            return none
        said = f"{count:,} {one if count == 1 else many}"
        return (f"{said}, typically {_typical(med)}"
                if med is not None and math.isfinite(med) else said)

    return " · ".join((
        half("turns", "build or review", "builds and reviews", "no builds or reviews"),
        half("pieces", "test piece", "test pieces", "no test pieces"),
    ))


def config_machines(cfg):
    """Recorded machines; Enter opens each one's page with its work marks (mark_row), its 7-day
    shortage (machine_short_first), the home's sessions at once (carried.value), its last 24
    hours (machine_hours) and last 7 days (machine_work).  Each machine that copies
    this one (standby.copies) is said on the row of the first listed machine but the home whose
    last reading names its host (machine_value), one machine one row, else under them on a row of
    its own; why they cannot be read under the rows.  One whose record says it takes over ends its
    machine's page with the row that makes it home (home_rows), and its own row opens a page of
    that row alone, else nothing.
    Last, `+ add a machine` takes an ssh address, or with none typed finds those that ran the
    line making a new machine one it adds (machines.join_line, under its field; machines.found),
    and writes each to config.toml once it answers (machines.add), else says why not."""
    on, off = ("●", "○") if terminal.utf8() else ("*", ".")

    def add_field(draw):
        join = machines.join_line()

        def around(line):             # under the field, the line a new machine is added by
            said = terminal.wrap("Run this on a new Linux machine or Mac, then type above the "
                                 "address it prints, or for a Linux machine on your Tailscale "
                                 "network just press Enter and ak finds it:",
                                 terminal.layout_width() - 4)
            return draw([line, "", *(terminal.styled(f"    {part}", "dim") for part in said),
                         *terminal.unbroken(f"    {join}")])
        name = terminal.field("    ", "its ssh address: a Host of ~/.ssh/config, a host name or "
                              "user@host", around=around)
        if name is None or terminal.is_esc(name):
            return ""
        name = name.strip()
        try:
            if name:
                names, why = [name], waited(lambda: machines.add(name), "config · machines",
                                            doing=f"asking {name}")
            else:
                names, why = waited(machines.found, "config · machines",
                                    doing="asking your Tailscale network")
        except Back:
            return ""
        if why:
            return why
        before = copy.deepcopy(cfg)
        cfg.setdefault("machines", {}).update({name: {} for name in names})
        return _saved(cfg, cfg, before)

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

    def home_rows(listed, host=None):
        """The row making home the stand-in whose record takes over, joined to machine `listed`,
        else, `listed` None, `host` on a row of its own, from `cfg` and the record as each draw
        and Enter read them (the owner, 24 Nov 2026: "my mac mini should be main hub, I can pick
        this").  Enter writes `home = "HOST"` at the top of config.toml (standby._told), or takes
        out the one naming it, the row blinking (config_page); once the record no longer takes
        over, it writes nothing and says so."""
        def takers():
            return [found for same, found, _, takes in stand_ins(machines.known())[0]
                    if takes in standby.OVER and same == listed and (listed or found == host)]

        def row(found):
            def pick(draw):
                if found not in takers():     # said, or config_page would blink the row
                    return f"{machines.label(found, cfg=cfg, host=found)} no longer takes over"
                before = copy.deepcopy(cfg)
                if cfg.pop("home", None) != found:      # it named another, or none: now this one
                    cfg["home"] = found
                return _saved(cfg, cfg, before)
            label, said, word = (("becoming the home", "after it is steady · Enter takes that back",
                                  "take back") if cfg.get("home") == found else
                                 ("make this the home",
                                  "home moves here after it is steady", "pick"))
            return (label, "home"), [(said, "dim")], (pick, word)
        return [row(found) for found in takers()]

    def mark_row(name, word, label, *said):
        """`label`, on where `name`'s work (machines.work) holds `word`, else off and `said` dim.
        Space flips `word` in its table's `work`, the home's the top of cfg's."""
        home = name == machines.HERE

        def flip():
            before = copy.deepcopy(cfg)
            work = machines.work(name, cfg)
            table = cfg if home else cfg.setdefault("machines", {}).setdefault(name, {})
            table["work"] = [item for item in ("turns", "tests")
                             if (item in work) != (item == word)]
            return _saved(cfg, cfg, before)
        held = word in machines.work(name, cfg)
        return (label, [(on, "accent") if held else (off, "dim"), ("on" if held else "off", None),
                        *((words, "dim") for words in said if not held)],
                ("mark", flip))

    def home_page(sessions, short_first, hours, week):
        def page():
            nonlocal cfg
            cfg = _reread(cfg)
            config.load()       # as on Machines' own page
            return [mark_row(machines.HERE, "turns", "builds and reviews",
                             "runs here only when no other machine takes it"),
                    mark_row(machines.HERE, "tests", "tests",
                             "run here only when no other machine takes them"),
                    ("short of first", short_first, None),
                    ("sessions at once", sessions, None), ("last 24 hours", hours, None),
                    ("last 7 days", week, None)], ""
        return page

    def work_page(name, short_first, hours, week):
        # the first draw uses the reading `opens` took under `waited`; later draws refresh it
        first = [hours]

        def page():
            nonlocal cfg
            cfg = _reread(cfg)
            if name not in machines._listed(cfg):   # removed elsewhere: closed, not written back
                return [], ""
            config.load()       # as on Machines' own page
            return [*(mark_row(name, word, label)
                      for word, label in (("turns", "builds and reviews"), ("tests", "tests"))),
                    ("short of first", short_first, None),
                    ("last 24 hours", first.pop() if first else machine_hours(name), None),
                    ("last 7 days", week, None), *home_rows(name)], ""
        return page

    def stand_in_opens(host, shown):
        def page():
            nonlocal cfg
            cfg = _reread(cfg)
            config.load()       # as on Machines' own page
            return home_rows(None, host), ""

        def open_page(draw):
            return config_page(f"machines · {shown}", page) or ""
        return open_page

    def opens(name, label):
        def read():
            now = time.time()
            series = machines.hours(name, now, 168)
            args = machine_short_first(series), machine_hours(name, series[-24:]), machine_work(name, now)
            return home_page(carried.value(now), *args) if name == machines.HERE else work_page(name, *args)

        def open_page(draw):
            # the history and readings read once as the page opens, as `Limits` reads it
            try:
                page = waited(read, f"config · machines · {label}",
                              doing=f"reading {label}'s history")
            except Back:
                return ""
            config_page(f"machines · {label}", page)
            return ""
        return open_page

    def page():
        nonlocal cfg
        cfg = _reread(cfg)
        known = machines.known()
        record = {machine.name: {"said": machine.said} for machine in known if machine.said}
        found, why = stand_ins(known)
        joined = {same: stand_in_value(age, takes, own=False)
                  for same, _, age, takes in found if same}
        apart_hosts = [host for same, host, _, _ in found if not same]
        apart = [((shown := machines.label(host, apart_hosts, cfg=cfg, record=record, host=host),
                   ("stand-in", host)), stand_in_value(age, takes),
                  stand_in_opens(host, shown) if takes in standby.OVER else None)
                 for same, host, age, takes in found if not same]
        def row_value(machine):
            work = machines.work(machine.name, cfg)
            # kept as one unit so runs and tests stay on one line and fold together on narrow rows
            marks = []
            for word, label in (("turns", "runs"), ("tests", "tests")):
                marks += [("  ", None)] * bool(marks) + [
                    (on, "accent") if word in work else (off, "dim"), (f" {label}", None)]
            return [marks, (machine_value(machine, joined.get(machine.name)), None)]
        names = [machine.name for machine in known]
        taken = {shown for (shown, _), _, _ in apart}
        rows = [((label := machines.label(machine.name, names, taken, cfg=cfg, record=record),
                  machine.name),
                 row_value(machine), opens(machine.name, label))
                for machine in known] + apart
        # a file that will not load closes the page, saying why on `c`; read last, so one
        # breaking under the reads above does too
        config.load()
        return [*rows, ("+ add a machine", "", add_field)], why
    config_page("machines", page)


def limit_shown(value):
    """One of config.POLICY's numbers as `Limits` says it, as config.toml writes a number
    (config.whole): 0, the limit off, as `off`."""
    return config.whole(value) if value else "off"


def limits_value(cfg):
    """`Limits`' value on `c`: each of config.POLICY's numbers in force (config.host_policy) with
    a short name (LIMIT_NAMES) under it, `review 3 rounds · executor 300 lines · orchestrator
    off`."""
    numbers = config.host_policy(cfg)
    return terminal.separator().join(f"{short} {limit_shown(numbers[key])}" + (
        f" {unit[:-1] if numbers[key] == 1 else unit}" if type(numbers[key]) is int and numbers[key] else "")
        for key, (_, short, unit, _) in LIMIT_NAMES.items() if short)


def limit_step(key, held, step):
    """`key`'s step (LIMIT_NAMES) next from `held` up, `step` 1, or down, -1, `no limit` over
    every number: one between steps, as typed by hand, moves onto the next; None past an end.
    A number with no steps moves onto the whole number beside `held`, none under 0."""
    if LIMIT_NAMES[key][3] is None:
        return held + step if held + step >= 0 else None
    rank = lambda value: (value == "no limit", value)
    return next((value for value in LIMIT_NAMES[key][3][::step]
                 if (rank(held) < rank(value) if step > 0 else rank(value) < rank(held))), None)


def config_limits(cfg):
    """`Limits`: each of LIMIT_NAMES' numbers a row (config_page) under its name there,
    its value and `default N` where that is not ak's default, then under each what it means,
    at 0 what off does (config.POLICY), and how its runs did (size_table):
    the tasks `your runs`' first line counts as it opens, and every own change,
    which has no builder and no reviewer. Read as the
    page opens and drawn again as the value moves, each explanation before its evidence.  ← and
    → move the pointed one a step (limit_step), saved to config.toml at once where
    config.host_policy takes it.  The owner's design of 5 Nov 2026."""
    from . import own     # here, not at the top: own imports menu
    # That design also said, after each table, what your runs would have done at its value,
    # counting finished runs where the tables count tasks (matrix.counted): one page showed two
    # counts that did not agree, the table already holding the evidence at every value.  Asked
    # on 1 Dec 2026 whether those sentences stay, the owner: "Remove them".
    # what the tables count is read off config.toml as it stands, as `your runs` reads it
    # (holding): one saved since `c` drew is in
    fresh = configured(cfg, NOT_READ)[0]
    # Counted over every task, a table mixed reviewers whose tasks went live 84% and 50% of the
    # time.  Asked on 8 Dec 2026 whether the tables count the tasks `your runs` counts, the
    # owner: "Build it".
    now, marked = team_over(fresh, fresh["defaults"])
    # back=False: a read left running would go on reading cfg while c changes it
    runs, _, paid, teams, *_ = waited(lambda: matrix.counted(fresh, with_own=True),
                                     "config · limits", doing=RUNS_DID, back=False)
    tasks = ledger.summed(own.teamed(teams, marked, fresh, now))
    whose = own.task_note(fresh, marked)

    def under(key, held, table, width, note):
        _, _, meaning, off = config.POLICY[key]
        said = [f"{meaning[0].upper()}{meaning[1:]}.", *[off] * (held == 0)]
        return ["", *("  " + part for text in said for part in terminal.wrap(text, width - 2)),
                *table, *([] if key == "orchestrator_lines" else note)]

    def take(key, value):
        try:
            config.host_policy({**cfg, key: value})
        except config.Error as exc:
            return f"config: {exc}"
        before = copy.deepcopy(cfg)
        cfg[key] = value
        return _saved(cfg, cfg, before)

    def page():
        nonlocal cfg
        cfg = _reread(cfg)
        numbers = config.host_policy(cfg)
        width = terminal.layout_width()
        note = ["", *(terminal.styled(line, "muted") for line in own.indented(whose, width))]
        tables = {"review_rounds": size_table.rounds(
                      tasks["rounds"], numbers["review_rounds"], width, paid),
                  "executor_lines": size_table.lines(
                      tasks["sizes"], numbers["executor_lines"], width, paid),
                  "orchestrator_lines": size_table.own_lines(
                      runs["own_sizes"], numbers["orchestrator_lines"], width, paid),
                  "extra_rounds": size_table.extra_rounds(
                      tasks["extra_rounds"], numbers["extra_rounds"], width, paid),
                  "rescope_findings": size_table.issues(
                      tasks["first_issues"], numbers["rescope_findings"], width, paid)}
        return [(LIMIT_NAMES[key][0],
                 [(limit_shown(numbers[key]), None),
                  *([] if numbers[key] == default else [(f"default {default}", "dim")])],
                 ("step", lambda step, key=key: limit_step(key, numbers[key], step),
                  lambda value, key=key: take(key, value)),
                 "", under(key, numbers[key], tables[key], width, note))
                for key, (default, *_) in config.POLICY.items()], ""
    config_page("limits", page, move=("limit", "value"))


def show_config(dry_run=False, keyboard=None, session=None):
    """`c`: every model in one matrix of new seats' roles ([defaults]) and the efforts, under
    each subscription's meter, then CONFIG_ROWS, agentkit's build under them, read with the
    menu's keyboard (config_matrix), so nothing is typed.  For seat `session` that matrix
    alone, of its own record's roles, one that will not read saying why instead.

    Providers, models, efforts and the two Discord secrets live here, the way they live in
    ~/.agentkit/config.toml and ~/.agentkit/secrets, so nobody opens either file; a seat's
    models live in its record, the one place its row and its runs read them from too.  A dry
    run, and a menu with no keyboard to read -- a pipe -- draw it once and read nothing.
    Returns the config as the screen left it; None when there was nothing to show.
    """
    try:
        cfg = config.load()
        selected = config.load_session(cfg, session) if session else None
    except config.Error as exc:
        if keyboard is not None:
            keyboard.give()
        pause(f"{session or 'config'}: {exc}")
        return None
    providers = usage.held(cfg) if session else {}     # what a flip is refused on
    if dry_run or keyboard is None or not keyboard.take():
        title, under = config_face(session)
        terminal.frame(title,
                       [*config_meters(cfg)[0],
                        *config_body(cfg, selected=selected, providers=providers,
                                     rows=under)[0],
                        *([] if session else note_lines(
                           f"Version {update.agentkit_version() or '?'}"))],
                       "esc back")
        return cfg
    return config_matrix(cfg, keyboard, session, selected, providers)


def config_face(session):
    """The title of `c` and its rows under the matrix: a seat's own page has the matrix alone."""
    return (f"{session} · models", ()) if session else ("config", CONFIG_ROWS)


class Unchanged(str):
    """A press's return where it changed nothing, saying nothing as one that did: it blinks
    nothing (the owner, 28 Nov 2026: "A press that changes nothing blinks nothing")."""


def cell_acts(cfg, drawn, selected, model, column, key="space", levels=None, marks=None, pool=False):
    """Whether `key` (`space` -- a click too -- or `w`) acts on `model`'s cell `column` on `c`:
    on new seats' page (`pool`) the last ticked orchestrator takes neither on its mark, nor `w` on
    its effort; on a seat's any marked one, the one in use, or the main a tick moved its seat off
    (`back_to`), takes no `w` on its mark or effort, and the one in use or that main no Space on
    its mark, while Space on the one a moved seat runs makes it its main; and a model of one
    effort already at that effort takes no Space or click on it
    (config_body, _config_matrix, flip_mark, continue_mark)."""
    if key == "w" or column < 3:
        if column % 3:
            return True
        if pool:
            return not any(
                has and set(marks if marks is not None and has is drawn else
                            role_choices.marked(cfg, has, "orchestrator")) == {model}
                for has in (drawn, selected))
        if key == "w":
            offered = config.offered(cfg)
            return not any(
                has and (model in (has.get("orchestrator"), has.get("back_to"))
                         or model in role_choices.names(has, "orchestrator", offered))
                for has in (drawn, selected))
        return not any(
            has and model in (has.get("orchestrator"), has.get("back_to"))
            and has.get("back_to") in (None, model)
            for has in (drawn, selected))
    levels = effort_levels(cfg["models"][model], cfg) if levels is None else levels
    shown = cell_efforts(cfg, drawn, model, list(config.ROLE_EFFORTS)[column - 3], marks)
    return len(shown) > 1 or levels != shown


def _check_mark(cfg, drawn, model, column, *, after_wait=False):
    """The config and any refusal for Space, checked again after a card or held efforts:
    another window may have listed a release or changed which model the name runs."""
    if after_wait and (now := _reread(cfg)) is not cfg:
        try:
            entry = config.model(now, model)
        except config.Error as exc:
            return now, str(exc)
        if any(entry[key] != cfg["models"][model].get(key) for key in ("harness", "model")):
            return now, CHANGED
        cfg = now
    # Selecting a member of the orchestrator pool also leaves a standing mark in place.
    if model in role_choices.names(drawn, list(config.ROLE_EFFORTS)[column]):
        return cfg, ""
    return cfg, _superseded_note(cfg, model)


def flip_mark(cfg, session, selected, held, model, column, providers, ask, born=False, save=None):
    """Space on `model`'s mark `column` (orch.role_mark's) on `c`, the one place deciding whose
    marks it flips: seat `session`'s (session_mark), the born row's (born_mark) or new seats'
    (defaults_mark).  A pick applies what the seat's page holds, `held`, first, as closing
    does, asking on `ask` (apply_held), what that could not do refusing it, and flips the marks
    as drawn (held_over): a model they use is taken out, one they do not put in, either left as
    it is if so already; new seats' last orchestrator stays, saying so (KEEP_ORCHESTRATOR); on
    the one a seat draws, or the one in use now, it does nothing and says nothing but on a
    moved seat's (cell_acts), and where it would add a main mark to a
    release with a newer one it says so (_superseded_note).  What to say under the rows, "", or
    Unchanged where it changed nothing."""
    # A mark is made at once and never held for the close: holding one failed review four times
    # over a config, login or record changing under the page, and the owner, 21 Nov 2026, asked
    # whether to drop it: "Keep marks instant".
    drawn = held_over(cfg, selected, held)
    pool = not (session or born)
    if not cell_acts(cfg, drawn, selected, model, column, pool=pool):
        return KEEP_ORCHESTRATOR if pool else Unchanged()
    cfg, note = _check_mark(cfg, drawn, model, column)
    if note:
        return note
    if held:
        if note := apply_held(cfg, (session, selected), held, ask, providers):
            return note
        cfg, note = _check_mark(cfg, drawn, model, column, after_wait=True)
        if note:
            return note
    if session:
        return session_mark(cfg, session, drawn, model, column, providers, ask)
    if born:
        return born_mark(cfg, selected, model, column, providers)
    return defaults_mark(cfg, selected, model, column, save)


def _defaults_role_mark(cfg, selected, model, column, providers):
    """Toggle one of new seats' marks, orchestrators via `role_draft.orchestrator`."""
    if column != 0:
        return orch.role_mark(cfg, selected, model, column, providers)
    try:
        changed = role_draft.orchestrator(cfg, selected, model)
    except config.Error as exc:
        return selected, str(exc)
    if changed == selected:
        return selected, ""
    kept = role_choices.marked(cfg, changed, "orchestrator")
    lead = model if model in kept else next(iter(kept))
    changed, note = orch.role_groups(cfg, changed, providers, orchestrator=lead)
    return (selected, note) if note else (changed, "")


def defaults_mark(cfg, selected, model, column, save=None):
    """Act on one of new seats' marks, `selected` being [defaults] or Apply's draft of them
    (_defaults_role_mark), and `save` it at once, no open seat changing.  What to say under the
    rows, or ""."""
    # a new seat takes `[defaults]` as marked (`born`), so no meter refuses one now
    changed, note = _defaults_role_mark(cfg, selected, model, column, {})
    return note if note or changed == selected else save(changed) if save else defaults_saved(cfg, selected, changed)


def continue_mark(cfg, session, selected, model, column, providers, save=None):
    """`w` on one of `c`'s marks, seat `session`'s or else new seats' `selected`, numbered as
    orch.role_mark numbers them and read where they are saved: a model off in that role goes
    last into its `continue_with` list, one `▒` out of it, and a main builder or reviewer (or
    one of several default orchestrators) is taken off as Space takes it off, refused where
    that is, then into the list unless there already; the last default orchestrator, and on a
    seat any marked one or the one in use, are refused, saying nothing (cell_acts), so `w` never
    moves a seat or saves a hidden fallback, and a release
    with a newer one goes into no list (_superseded_note).  Saved as a mark is, on the
    seat's record as it stands (roles_saved), else by the page's `save`.  What to say
    under the rows, "", or None where refused unsaid."""
    role = ("orchestrator", "workers", "reviewers")[column]     # the record's, in that order
    shown = (selected.get("continue_with") or {}).get(role, ())     # the list the page draws
    pool = not session
    # Say so before a seat that moved to this model since the draw can silence the press.
    if model not in shown and (note := _superseded_note(cfg, model)):
        return note

    def change(record, now):
        if not cell_acts(now, record, record, model, column, "w", pool=pool):
            return record, None
        later = record.get("continue_with") or {}
        names = later.get(role, [])
        # a release with a newer one, as the page's `cfg` names it, goes into no list, as drawn
        # or as saved since: `w` acts on it only where both hold it there already
        if not (model in shown and model in names) and (note := _superseded_note(cfg, model)):
            return record, note
        mark = orch.role_texts(record, model, ROLE_MARKS[0], config.offered(now), pool=pool)[column]
        if column == 2 and mark != "▒":
            try:
                if staffing.barred_reviewer(now, model):
                    return record, (orch.role_note(now, [(model, "review")], providers)
                                    or "marked models cannot run here")
            except config.Error as exc:
                return record, str(exc)
        changed, note = ((_defaults_role_mark if pool else orch.role_mark)(
            now, record, model, column, providers) if mark == "■" else (record, ""))
        return {**changed, "continue_with": {**later, role: (
            [name for name in names if name != model] if mark == "▒"
            else names if model in names else [*names, model])}}, note
    if session:
        return roles_saved(cfg, session, selected, change)
    changed, note = change(selected, cfg)
    return note if note != "" else save(changed) if save else defaults_saved(cfg, selected, changed)


def tick_effort(cfg, session, selected, held, model, column, word, providers, ask, born, save):
    """Tick or untick `word` for `model` in the role of `c`'s `column`, as drawn
    (role_draft.toggle): saved at once on seat `session`'s record as it stands (roles_saved),
    else by the page's `save`.  The last one unticked is Space on the model's mark (flip_mark),
    but the orchestrator a seat runs stays, saying so (KEEP_ORCHESTRATOR).  A step the page holds on that cell, in `held`, is
    ticked with it and held no more.  What to say under the rows, "", or Unchanged where it
    changed nothing."""
    role = list(config.ROLE_EFFORTS)[column % 3]
    cell = model, config.ROLE_EFFORTS[role]
    step = {cell: held[cell]} if cell in held else {}
    levels = effort_levels(cfg["models"][model], cfg)
    ticked = ticked_efforts(cfg, held_over(cfg, selected, step), model, column)
    on = word in ticked
    if ticked == [word]:
        if (session or born) and column % 3 == 0:
            return KEEP_ORCHESTRATOR
        return flip_mark(cfg, session, selected, held, model, column % 3, providers, ask, born, save)

    def change(record, now):
        drawn = held_over(now, record, step)
        if (word in ticked_efforts(now, drawn, model, column)) != on:
            return record, ""       # another window ticked or unticked it since the draw
        changed = role_draft.toggle(now, drawn, role, model, word, levels)
        return record if changed is drawn else changed, ""
    if session:
        note = roles_saved(cfg, session, selected, change)
    else:
        changed = change(selected, cfg)[0]
        note = Unchanged() if changed is selected else save(changed)
    if not note and not isinstance(note, Unchanged):
        held.pop(cell, None)
    return note


def defaults_saved(cfg, selected, changed, before=None):
    """New seats' role groups as `changed` has them, saved at once with the models `cfg`
    changed from `before` (_saved), and then into `cfg` and `selected`; a save not taken leaves
    `selected` alone and says why.  What to say under the rows, or ""."""
    note = _saved(cfg, cfg, copy.deepcopy(cfg) if before is None else before, changed)
    if not note:
        cfg["defaults"] = copy.deepcopy(changed)
        selected.update(changed)
    return note


@terminal.clicks_its_own
def apply_defaults(cfg, grid, clock=None, roles=(), changed=()):
    """`a` on new seats' `c`: ticked roles (`roles`, `changed` first) go to ticked sessions (`current_roles.batch`).
    `grid` runs new seats' page over a draft that follows new seats until edited; every press ticks its role."""
    from . import audit, watch     # both import this module

    listed, closed, labels = None, {}, None
    selection = apply_panel.SessionSelection()
    included, guess = {*roles, *changed}, set(roles).difference(changed)    # one only last worked in: a guess
    # new seats' settings as last followed; and what the grid showed ticked then or at an Enter
    draft = copy.deepcopy(cfg["defaults"])
    original, edited = copy.deepcopy(draft), False

    def follow(now):
        nonlocal cfg, original, labels
        if now is not cfg or labels is None:
            labels = session_rosters.model_labels(now)
        cfg = now
        if not edited and draft != now["defaults"]:
            marks_read(now, None, draft)
            original = copy.deepcopy(draft)

    def save(changed):
        nonlocal edited, original
        if touched := current_roles.differing(cfg, draft, changed):
            # the first role changed takes the guess's place: a builder dropped restarts no session
            included.difference_update(guess)
            guess.clear()
            included.update(touched)
            # what a press takes out goes from every ticked session, not only where new seats had it
            original = current_roles.either(cfg, original, draft, touched, changed)
        if changed != draft:
            if not edited:
                # Freeze every model's efforts so an edited draft stops following [models] too.
                frozen = {n: config.efforts_of(e) for n, e in cfg["models"].items() if isinstance(e, dict)}
                original = {**original, "efforts": copy.deepcopy(frozen)}
                changed = {**changed, "efforts": {**frozen, **(changed.get("efforts") or {})}}
                edited = True
            draft.clear()
            draft.update(changed)
        return ""

    def read_live(enter=False):
        """Read records after the listing to follow a seat renamed between the two."""
        nonlocal listed, closed
        follow(_reread(cfg))
        records = config.session_records()
        stopped = {name for name in records if watch.seat_stopped_at(name)}
        missing = set(records)
        for socket, mark in ((None, ""), ("", f"#{{{orch.MARK}}} ")):
            rc, out = orch.tmux_out("list-sessions", "-F", mark + "#{session_name}", socket=socket)
            if rc and not (rc == 1 and orch.no_server(out)):
                # Only a confirmed absence warrants a lookup that can record a conversation.
                missing = listed[-1] if listed else None
                break
            held = set(out.splitlines()) if not rc else set()
            missing = {name for name in missing if (f"1 {name}" if mark else name) not in held}
            if not missing:
                break
        else:
            missing = {name for name in missing if name in stopped or not (
                orch.seat_plugin(records[name], cfg).always_offered or orch.needs_owner(name)
                or orch.resumable(records[name], cfg))}
        if enter or listed != (cfg, records, stopped, missing):
            closed = {s["name"]: s.get("closed") for s in orch.listing(reconcile=False)}
            before, records = records, config.session_records()
            listed = (cfg, records, stopped, missing) if before.keys() == records.keys() else None
        name_of = selection.namer(records)
        names = dict.fromkeys(name_of(name) for name in closed if not closed[name])
        names.pop(name_of(audit.NAME), None)
        return {name: {k: v for k, v in records[name].items() if k != "seen"}
                for name in names if name in records and not closed.get(name)}, records

    destinations = {}
    previous, question, work, restarted = None, None, {}, frozenset()

    def ask(enter):
        nonlocal previous, question, work, restarted
        ticked = selection.selected(read_live(enter=True)[0] if enter else None)
        # running_panes asks tmux about every seat.  Enter always checks again.
        now = cfg, ticked, frozenset(included), copy.deepcopy(draft), original
        if not enter and previous == now:
            return question
        previous, checked_records = now, dict(ticked)
        proposed, refused = current_roles.batch(cfg, checked_records, checked_records, original, draft, included)
        sheet.kept = {(m, n): e for n, role in enumerate(config.ROLE_EFFORTS) if n
                      for m, e in current_roles.kept(cfg, checked_records, proposed, role).items()}
        rest = () if proposed else current_roles.unticked(cfg, checked_records, original, draft, included)
        sheet.rest = rest, {} if proposed else current_roles.own_marks(
            cfg, checked_records, original, draft, rest)
        if not proposed:
            question, work, restarted = None, {}, frozenset()
            return None
        def why(n):
            try:
                config._as_read(cfg, n, copy.deepcopy(checked_records[n]))
            except config.Error as exc:
                return str(exc)
            return f"{config.session_path(n)}: orchestrator must be a model name"
        work = {n: proposed[n] if n in proposed else why(n) for n in checked_records if n in proposed or n in refused}
        pool = role_choices.marked(cfg, draft, "orchestrator") if "orchestrator" in included else {}
        moving = [n for n, c in proposed.items() if c.switch_orchestrator]
        pane_of = (orch.running_panes() if moving else {}).get
        restarts = [n for n in moving if any(not orch.switch_lines(cfg, n, m, e, pane_of) for m, es in pool.items() for e in es)]
        means = ()
        if restarts:
            parts = []
            for lead, efforts in pool.items():
                harness, model = config.worker_model(cfg, lead)
                label = labels[lead]
                shown = session_rosters._display(label)
                # A live redraw can reuse a label even after the old snapshot leaves the config.
                seen = destinations.setdefault(shown, set())
                seen.add((lead, harness, model))
                if len(seen) > 1 or [*map(session_rosters._display, labels.values())].count(shown) > 1:
                    label += f" [{lead}, {harness}, {model or config.DEFAULT_MODEL}]"
                parts.extend(f"{label} at {effort}" for effort in efforts)
            means = (restarts, f"restart{'s' * (len(restarts) == 1)} on "
                               f"{' or '.join(parts)}.")          # one of them, drawn for each
        runs = {n: (cfg["models"].get(n, {}).get("provider"), *config.worker_model(cfg, n))
                for n in current_roles.given_models(cfg, checked_records, proposed, pool)}
        tok = apply_panel.SessionSelection.seat_token
        restarted = frozenset(tok(checked_records[n]) for n in restarts)
        question = (f"apply to {len(proposed)}", means, (
            len(checked_records), [(tok(checked_records[n]), v) for n, v in work.items()],
            tuple((m, tuple(es)) for m, es in pool.items()) if moving else (), runs))
        return question

    def look(now, here):    # before the grid is drawn: new seats, the sessions, what Enter changes
        nonlocal asked
        follow(now)
        here, asked = selection.refresh(*read_live(), here=here), ask(False)
        return here

    def apply_once(shown_lines, shown_places):
        terminal.frame("config", shown_lines, "", places=shown_places)
        providers = usage.held(cfg)       # what orders a move's logins, as `c` reads them
        held, updated = {}, 0
        try:
            for done, (name, moving) in enumerate(work.items()):
                terminal.counting("applying", done, len(work))
                if isinstance(moving, str):
                    note = moving
                else:
                    try:
                        if moving.roles or moving.continues or moving.drop_back_to:
                            config.change_session(
                                name, lambda data, _now: current_roles.changes(
                                    cfg, data, original, draft, included).with_workers(cfg, data))
                    except (config.Error, OSError) as exc:
                        note = str(exc)
                    else:
                        lead = moving.switch_orchestrator and orch.choose({**cfg, "defaults": draft}, providers)[0]
                        note = lead and orch.switch_orchestrator(
                            cfg, name, lead, providers, effort=role_choices.draw(cfg, draft, "orchestrator", lead))
                        # after the move, a restart's launch dressing a bar with no word yet
                        handback.redress_seat(name)
                if note:
                    held.setdefault(terminal.plain(note), []).append(name)
                else:
                    updated += 1
        finally:
            if terminal.taken():
                terminal.drop_keys()
        if clock is not None:
            clock.sweep()
        return updated, held

    # The list starts folded and opens under the models where they leave it half the page.  The
    # owner, 14 Dec 2026, on a list that took the page over: "I liked it before where it was sort
    # of like a dropdown menu".
    opened, turn, outcome, asked, confirmed, laid = False, True, None, None, True, ()
    said, sheet = {}, SimpleNamespace(clock=clock, save=save, follow=look, targets=[],
                                      here=("role", *[*roles, *changed][:1]))

    def lay(page, here, top, make_keys, note):
        """Lay the panel under the models' page; None once no session is left."""
        nonlocal turn, asked, confirmed, laid
        while True:
            if not (seats := selection.seats):
                said["no session to apply them to"] = []
                return None
            moving = [m for m in work.values() if not isinstance(m, str)]
            what = apply_panel.change(moving, labels, *sheet.rest)
            panel, hits, targets = apply_panel.render(
                cfg, included, seats, selection.checked, len(moving), expanded=opened,
                labels=labels, what=what, at=None if terminal.away() else here)
            width = terminal.layout_width() - 2
            said_now = terminal.wrap(apply_panel._status(
                included, len(selection.checked), len(moving), what, width), width)
            panel, status = panel[:-len(said_now)], panel[-len(said_now):]
            sheet.targets, listed_here = targets, here[0] not in GRID
            if listed_here and here not in targets:
                here = targets[0]
                continue
            space = "mark" if here != ("choose",) else "fold" if opened else "open"
            keyed = lambda enter: (terminal.keys("esc back", space=space, enter=enter)
                                   if listed_here else make_keys(True, enter))
            keys, (over, meters, body, places, moves) = keyed(asked and asked[0]), page
            places = {**places, **{len(body) + 1 + line: place for line, place in hits.items()}}
            body = [*body, "", *panel]
            if asked and asked[1]:
                # Cut and escaped only as drawn: the live recheck compares `asked` as it is.  One
                # line of names at most, as every line here is taken from the models above.
                names, what = asked[1]
                lead = first_names(names, lambda lead: terminal.cells(lead) <= width)
                meaning = session_rosters._display(terminal.plain(f"{lead} {what}"))
                status.extend(terminal.styled("  " + line, "dim") for line in terminal.wrap(meaning, width))
            under, confirmed = note_lines(note), True
            if outcome is not None:
                updated, refused, seen_pool, seen_runs, seen_restarts = outcome
                done = f"{terminal.glyph('done')} {updated} session{'s' * (updated != 1)} updated" if updated else ""
                under = ["  " + terminal.styled(part, "done")
                         for part in (terminal.wrap(done, width) if done else ())]
            if not asked:       # every session it names may take more lines than the controls leave it
                total = page_room(under, keys, over)
                most = max(1, total - max(LEAST, total // 2))
                if len(said_now) > most:
                    status[most - 1:] = ["  " + terminal.styled(
                        terminal.cut(" ".join(said_now[most - 1:]), width), "muted")]
            if outcome is None:
                under = [*status, *under]
            else:
                if sheet.rest[1] and not refused:       # what the sessions just updated keep
                    under.extend(status)
                if refused:
                    total = page_room((), keys, over) - len(under)
                    budget = (total - len(body) if total > len(body) else
                              total - len(panel) if total > len(panel) else
                              max(1, total - max(LEAST, total // 2)))
                    text = said_once("", refused, budget + 1)
                    under.extend("  " + terminal.styled(part, "dim")
                                 for line in text.splitlines() for part in terminal.wrap(line, width))
                confirmed = not restarted or (
                    asked[2][2:] == (seen_pool, seen_runs) and restarted <= seen_restarts)
            if asked and (page_room(under, keys) < 0 or page_room(status, keys) < 0):
                # Never answer a question scrolled off the screen.
                asked = None
                keys = keyed(None)
                under = under[:max(0, page_room([], keys) - 2)] + ["  Enlarge the terminal to confirm."]
            over, meters, body, places, moves = meters_led((over, meters), body, places,
                                                           under, keys, moves)
            if turn:     # Apply or its list just opened: from the heading if left under half the page
                line = next(line for line, (_, cells) in places.items()
                            if any(cell[3:] == (("choose",),) for cell in cells))
                first, room = matrix_page(body, places, here, top, under, keys, over)
                top, turn = line if line - first > room // 2 else top, False
            laid = over, body, places, status, keys
            return over, meters, body, places, moves, under, keys, here, top, asked and asked[0]

    def press(act, here, top, lists):
        """A key of the panel's own, or Enter where no effort `lists` its choices, which applies:
        where the highlight goes; None for the models' own."""
        nonlocal included, opened, turn, outcome, original
        outcome, (over, body, places, status, keys) = None, laid
        if act == "back" and opened:
            opened = False
            return ("choose",) if here in sheet.targets else here
        if act == "enter" and not lists and here[0] != "usage":     # a meter opens
            if asked and confirmed and ask(True) == asked and terminal.as_drawn():
                first, room = matrix_page(body, places, here, top, status, keys, over)
                page, spots = page_shown(body, places, here, first, room, len(over))
                outcome = (*apply_once([*over, *page, *status], spots),
                           asked[2][2], asked[2][3], restarted)
                if outcome[0]:
                    original = current_roles.either(cfg, original, draft, included)
                    guess.clear()
            return here
        if act == "back" or here not in sheet.targets:
            return None
        if act == "space" and here == ("choose",):
            opened = turn = not opened
        elif act == "space" and here[0] == "role":
            included ^= {here[1]}
            guess.discard(here[1])
        elif act == "space":
            selection.mark(here, sheet.targets)
        return here
    sheet.lay, sheet.press = lay, press
    grid(draft, sheet)
    return said


def first_names(names, fits):
    """Every one of `names` where that `fits`, else the first ones, at least one, and how many more."""
    for count in range(len(names), 0, -1):
        lead = ", ".join(names[:count]) + (f" and {len(names) - count} more"
                                           if count < len(names) else "")
        if count == 1 or fits(lead):
            return lead


def said_once(told, held, room):
    """`told`, then what `a` said (apply_defaults), `held`, in the `room` lines the rows leave a
    note (note_lines) and no more, at this draw's width: each reason once, led by the seats it
    held, every name where they fit its line, else the first ones and how many more; where the
    reasons do not fit, the most of the first that do, at least the first, and a last line saying
    how many more there are, before which `told`'s own lines give way, and then that count; a
    first reason taller than the lines left names fewer seats until it fits them, so what was
    refused is read whole, and one no fewer names fit is cut to them, ending in `…`."""
    if not held:
        return told
    width = terminal.layout_width() - 2       # a note's line (note_lines)

    def led(why, names, lines=None):
        lead = first_names(names, lambda lead: terminal.cells(lead) < width and (     # and its colon
            lines is None or len(terminal.wrap(f"{lead}: {why}", width)) <= lines))
        return f"{lead}: {why}" if lead else why

    def tall(lines):
        return sum(len(terminal.wrap(line, width)) for line in lines)

    head = told.splitlines()
    reasons = [led(why, names) for why, names in held.items()]
    shown = len(reasons)
    while shown > 1 and tall(head + reasons[:shown]) + (shown < len(reasons)) >= room:
        shown -= 1
    if tall(reasons[shown:]) == 1:
        shown = len(reasons)        # its count would take its line and say less
    more = len(reasons) - shown
    said = [*reasons[:shown], *([f"{more} more reason{'s' * (more > 1)}"] if more else [])]
    while head and tall(head + said) >= room:
        head.pop()
    if tall(said) >= room:      # no line for more: the first reason, under the note's blank line
        keep = max(1, room - 1)
        lines = terminal.wrap(led(*next(iter(held.items())), keep), width)
        said = lines if len(lines) <= keep else [
            *lines[:keep - 1], terminal.cut(" ".join(lines[keep - 1:]), width)]
    return "\n".join(head + said)


def born_mark(cfg, selected, model, column, providers):
    """Act on one of the born row's marks (born_models), in `selected` alone: the seat is not
    made yet.  An orchestrator picked opens at one of its marked efforts, drawn on its first pick
    alone (`drawn`), so one stepped by hand stands when it is picked again.  What to say under
    the rows, or ""."""
    changed, note = orch.role_mark(cfg, selected, model, column, providers)
    drawn = selected.get("drawn", [selected["orchestrator"]])     # `born` drew the first one's
    if column == 0 and not note and model not in drawn:
        changed.update(orch.drawn_effort(cfg, model, changed), drawn=[*drawn, model])
    selected.update(changed)
    return note


def session_mark(cfg, name, selected, model, column, providers, ask=None):
    """Act on one of a session's marks, saving it to the session's record at once.

    `column` is 0 for the orchestrator and 1 for executes and 2 for reviews, as
    `orch.role_mark` numbers them. The one a moved seat runs becomes its main, saved as the
    other marks are (roles_saved), as nothing restarts. For another, where the running harness
    takes the move in place (orch.switch_lines), ask for `Switch` first. Read the page's config
    again on confirmation and start the move afresh (switch_waited). It can still refuse or ask
    for `Restart` if the pane ended while the card was up.
    An executor or reviewer mark flips at once on the current record (roles_saved). The role
    gains the model `selected` shows unmarked or loses the one it shows marked.
    Either role may be left empty, and a flip leaving no allowed pair is refused. A
    run launched afterwards reads the record as left here; one already going keeps the groups
    its receipt saved. A refusal, a move not picked or a save that fails leaves the record, and
    `selected`, alone.  What to say under the rows, or "".
    """
    if column == 0:
        refused = ""

        def confirm(*card):
            nonlocal cfg, refused
            if not ask(*card):
                return False
            cfg, refused = _check_mark(cfg, selected, model, column, after_wait=True)
            return not refused

        record = selection_of(cfg, name)
        if record and record.get("back_to") and record["orchestrator"] == model:
            # The owner, 22 Dec 2026, of a seat a tick moved: "don't make them continue with" its
            # old main, "Just switch fully": its pick of the model it runs keeps it there
            return roles_saved(cfg, name, selected, lambda record, now: ({
                key: value for key, value in record.items()
                if key != "back_to" or record["orchestrator"] != model}, ""))
        if ask and record:
            name = config.resolve_session(name)
            shown = config.model_at(cfg, record, model, "orchestrator")

            @look.one_look()
            def in_place():
                # Skip the pane check only when a clean list-sessions proves the seat absent:
                # a checkout path with a tab or newline is omitted by orch.find, and a failed
                # or timed-out listing does not prove absence.
                if not orch.find(name):
                    rc, names = orch.tmux_out("list-sessions", "-F", "#{session_name}",
                                              socket=orch.socket_name())
                    if rc == 0 and name not in names.split("\n"):
                        return None
                # Another page may have saved a new effort. If the raw record fails,
                # let the session reader diagnose that same record.
                try:
                    return orch.switch_lines(cfg, name, model)
                except (KeyError, TypeError, ValueError):
                    config.load_session(cfg, name)
                    raise

            try:
                lines = _wait_job(in_place, "switching", f"switching {name} to {shown}")
            except config.Error as exc:
                return str(exc)
            if lines:
                question = SWITCH_ASK.format(name, config.model_name(cfg, model))
                if not confirm(question, SWITCH_MEANS, "Switch"):
                    return refused
        note = switch_waited(cfg, name, model, providers=providers, ask=ask and confirm)
        if note == "":
            selected["orchestrator"] = model
        return refused or note or ""
    return roles_saved(cfg, name, selected, lambda record, now: orch.role_mark(
        now, record, model, column, providers, shown=selected))


# A production project's feature switches are live data in the project, reached through the one
# command its AGENTS.md names under `features:`: `list`, and `set <id> you|everyone on|off`.
FEATURES_EVERY = 60     # how old a project's last `list` grows before the menu asks again
FEATURES_WAIT = 20      # the longest `list` or `set` is waited for
FEATURES_HEADS = ("you", "everyone")
_SWITCHES = {}          # checkout -> its last answer: rows, why there are none, when asked
_HANDED = {}            # checkout -> the rows another process's read drew (`switches_handed`)
_SWITCHES_LOCK = threading.Lock()


def switches_command(checkout):
    """The command a checkout's AGENTS.md names for its feature switches, or None."""
    return gitcall.declared(checkout, "features")


def features_run(checkout, *words):
    """The project's features command with `words` after it, as `gitcall.project_answer` runs a
    project's own command: (its JSON answer, "") or (None, the one line saying why)."""
    command = switches_command(checkout)
    if not command:
        return None, "AGENTS.md names no features command"
    return gitcall.project_answer(f"{command} {shlex.join(map(str, words))}", checkout,
                                  FEATURES_WAIT, words[0])


def switches_handed(groups):
    """The feature rows a read made in another process drew (`warm`) stay each heading's count
    until this one's own `list` answers: its read behind that first frame would else hide it.
    A later read drawing none hands none.  The heading's alone: the features screen draws only
    what a `list` answered here (`show_features`), so no key flips a mark the project has since
    locked or dropped."""
    for project in groups[0]:
        if isinstance(project, dict) and "switches" in project:
            _HANDED[str(project["checkout"])] = project["switches"]


def switches(checkout, every=FEATURES_EVERY):
    """The checkout's feature rows as its `list` last answered; before any, those its heading was
    handed (`switches_handed`), else None; never waits.

    Once the last `list` was asked `every` seconds ago and none is going, it is asked again in
    a thread of its own, and the draw after its answer lands shows it (`Live.watch`).
    """
    with _SWITCHES_LOCK:
        entry = _SWITCHES.setdefault(str(checkout), {"rows": None, "error": "", "asked": None,
                                                     "going": False, "set": 0, "flips": {}})
        if switches_due(entry, every):
            entry["asked"], entry["going"] = motion.moment(), True     # the rule glides from it
            threading.Thread(target=_list_switches, args=(checkout, entry), daemon=True).start()
        return _HANDED.get(str(checkout)) if entry["rows"] is None else entry["rows"]


def switches_due(entry, every=FEATURES_EVERY):
    """Whether a checkout's `list` is asked again at its next `switches`: none going, and none
    asked within `every` seconds.  Under `_SWITCHES_LOCK`."""
    return not entry["going"] and (entry["asked"] is None
                                   or motion.moment() - entry["asked"] >= every)


def switch_rows(answer):
    """The switches a features `list` answered, each a row with an id; None for no list."""
    return ([row for row in answer if isinstance(row, dict) and "id" in row]
            if isinstance(answer, list) else None)


def _list_switches(checkout, entry):
    asked = time.monotonic()
    answer, why = features_run(checkout, "list")
    rows = switch_rows(answer)
    with _SWITCHES_LOCK:
        entry["going"] = False
        if entry["set"] > asked:
            return          # a flip answered while this was asked: this list is older than it
        if rows is not None:
            entry["rows"] = rows      # a new list, never the old one changed: Live.watch compares
        entry["error"] = "" if rows is not None else why or "list answered no list"


def _feature_state(row):
    """What a feature row shows on screen: (id, name, you_mark, everyone_mark), each mark None
    for `—`, True for `●`, False for `○`."""
    everyone = bool(row.get("everyone"))
    return (row["id"], str(row.get("name") or row["id"]),
            None if row.get("you_switchable") is False else everyone or bool(row.get("you")),
            everyone)


def features_body(rows, at=None, column=0, moves=None):
    """A project's switches' lines, and where its features sit on them: {line: (row, cells)}.

    Every feature once, its name, then a mark under `you` and under `everyone`: `●` on, in
    working's blue under `you` and done's green under `everyone`, and `○` (dim) off -- the
    owner's pick of 18 Oct 2026.  One on for everyone is on for you too, and one the project does not let you
    switch for yourself has `—` under `you`.  `at` is the highlighted feature's id and `column`
    its cell the keys act on; `cells` are config_body's, for a click, and `moves` is handed its
    marks as config_body hands its own.
    """
    room, utf = terminal.layout_width(), terminal.utf8()
    on, off, fixed = ("●", "○", "—") if utf else ("*", ".", "-")
    glyph = {True: on, False: off, None: fixed}
    widths = [terminal.cells(head) for head in FEATURES_HEADS]
    states = [_feature_state(row) for row in rows]
    label = min(max(terminal.cells(name) for _, name, *_ in states),
                max(1, room - 2 - sum(2 + width for width in widths)))
    lines = [terminal.styled((" " * (2 + label) + "".join(
        "  " + terminal.pad(head, width) for head, width in zip(FEATURES_HEADS, widths))).rstrip(),
        "dim")]
    places = {}
    for feature, name, you, everyone in states:
        shown = terminal.cut(name, label)
        line = "  " + shown + " " * (label - terminal.cells(shown))
        cells, first = [], 2 + label + 1
        for number, (value, width) in enumerate(zip((you, everyone), widths)):
            text = glyph[value]
            kind = "dim" if not value else ("accent", "ok")[number]
            line += "  " + terminal.toggle(text, width, kind, at == feature and number == column)
            if moves is not None:
                moves.append((len(lines), ("mark", feature, number), text, motion.toggled(
                    text, width, kind, at == feature, first + 2)))
            if value is not None:
                cells.append((first + 2, first + 1 + width, number))
            first += 2 + width
        places[len(lines)] = (("feature", feature), cells)
        line = line.rstrip()
        lines.append(terminal.highlight(line, band=False) if at == feature else line)
    return lines, places


def feature_switchable(rows, feature, column):
    """`feature`'s row in `rows` when `column` of it can be switched, else None: a `—` under
    `you` (`you_switchable` is False) asks the project nothing and blinks nothing."""
    row = next((row for row in rows or () if row["id"] == feature), None)
    return None if row is None or column == 0 and row.get("you_switchable") is False else row


def features_flip(checkout, feature, column, *, row=None, answered=None):
    """One mark flipped by the project's own `set`, and the row it answers with drawn; what to
    say under the rows, or "".  A failed `set` changes no mark and says why in one line, and
    one of a feature asked again before it answered -- from the screen opened again after Esc
    -- is not drawn: the later one is.  Where `answered` is given, the row `set` answered is
    appended under `_SWITCHES_LOCK` alongside `entry["rows"]`."""
    with _SWITCHES_LOCK:
        entry = _SWITCHES[str(checkout)]
        if row is None:
            row = feature_switchable(entry["rows"], feature, column)
    if row is None:
        return ""
    on = not (row.get("everyone") or column == 0 and row.get("you"))
    with _SWITCHES_LOCK:
        asked = entry["flips"][feature] = time.monotonic()
    answer, why = features_run(checkout, "set", feature, FEATURES_HEADS[column],
                               "on" if on else "off")
    if not isinstance(answer, dict) or answer.get("id") != feature:
        return why or "set answered no row"
    with _SWITCHES_LOCK:
        if entry["flips"][feature] != asked:
            return ""
        entry["rows"] = [answer if row["id"] == feature else row for row in entry["rows"]]
        entry["set"] = time.monotonic()
        if answered is not None:
            answered.append(answer)
    return ""


@terminal.clicks_its_own
def show_features(checkout, dry_run=False):
    """`agentkit · <project>`: its feature switches, flipped with the matrix's keys until Esc.

    The screen asks for a fresh `list` every TICK and on hub wakes between flips.  It draws
    the project's own answer (`switches`) within STIR of landing and never waits for it.
    Where colour moves the rule glides while asking and the answer is drawn within a frame
    of landing: the first rows on a screen opened before them coming up where they land, as a
    page's rows do (`motion.fading`), under the header and rule as they stand; then one feature
    gone alone fading out where it stood (`fade_out`) before the list without it is drawn as it
    is, one arriving alone coming up where it lands by itself, the rule still meanwhile, and any
    other change drawn as it is at once (`alone`).
    ↑/↓ move between features and ←/→ between `you` and `everyone`; Space or a click flips a
    mark by calling the project's `set` at once, off the drawing thread, the rule gliding the
    same way; once `set` answers with another mark for that switch than it had when pressed,
    its cell blinks where the screen last drew it (`blink`) before the answered row is drawn,
    a mark it changed filling or emptying; a flip before that is let go.  What a `set` could
    not do is one dim line under the rows, the mark as it was and shaking, until the next key;
    a `list` that failed is one too, for as long as the rows drawn are older than it.  A dry
    run draws it once.
    """
    with _HubWake() as hub:
        return _features(checkout, dry_run, hub)


def _features(checkout, dry_run, hub):
    """show_features' screen, drawn again on `hub`'s word."""
    here, column, top, note, clock = None, 0, 0, "", motion.Clock(page=True)

    flip = flipped = drawn = None   # the `set` asked from here, its mark, and the rows last drawn
    answered = []                   # the row the `set` now going answered with, under _SWITCHES_LOCK
    first = None                    # the rows the first list brought to the screen up before it
    placed = {}                     # screen rows the last frame placed each feature on

    def fetched():      # when the `set` or else the list now going was asked, till it lands
        entry = _SWITCHES[str(checkout)]
        return (flip.began if flip and not answered and flip.is_alive()
                else entry["asked"] if entry["going"] else None)

    while True:
        switches(checkout, TICK)
        setting = flip is not None
        with _SWITCHES_LOCK:
            began = fetched()       # looked at before what it lands in is read
            done = flip is not None and (bool(answered) or not flip.is_alive())
            features = _SWITCHES[str(checkout)]["rows"]
        if done:
            note, flip = flip.answer(), None
            feature, flipped_col, before = flipped
            if note:
                clock.touch(("mark", feature, flipped_col))  # refused: the mark shakes
            elif answered and _feature_state(answered[0])[2 + flipped_col] != before:
                blink(held_cells(places, ("feature", feature), flipped_col))
            answered = []
            with _SWITCHES_LOCK:
                began = fetched()
                features = _SWITCHES[str(checkout)]["rows"]
        rows = [("feature", row["id"]) for row in features or ()]
        if features is not None:
            states = [_feature_state(row) for row in features]
            if drawn is None and clock.up:      # the first list landed on the screen up: its
                first = states                  # rows come up where they land, till a list
                clock.touch(("rows",))          # changes them; the highlight with them, at rest
                clock.hold()
            elif drawn is not None and [state[0] for state in states] != [
                    state[0] for state in drawn]:
                gone = alone(states, drawn)
                if gone and not setting and fade_placed(clock, placed, ("feature", gone[0])):
                    began = fetched()
                # drawn as it now is: what was still moving, page and highlight, at rest, but for
                # one feature arriving alone, which comes up where it lands
                clock.forget()
                if came := alone(drawn, states):
                    clock.touch(("came", came[0]))
            drawn = states
        here = here if here in rows else rows[0] if rows else None
        moves = []
        body, places = (features_body(features, None if terminal.away() else here[1], column,
                                      moves) if features else ([], {}))
        if drawn == first:
            moves += [(n, ("rows",), None, motion.fading(line)) for n, line in enumerate(body)]
        # a feature arriving alone comes up by itself: a `set` still asked glides the rule
        # (motion.fetching, WAIT after it is asked) only once that row is up, from the frame
        # first showing it, which one off the page never has
        up = max((since + motion.FADE for (what, *_), since in clock.touched.items()
                  if what == "came" and since < math.inf), default=-math.inf)
        glides = None if began is None else max(began, up - motion.WAIT)

        def comes_up(line):
            def start(clock, row, since, before):
                motion.fading(line)(clock, row, since, before)
                if glides is not None:
                    motion.fetching(clock, max(glides, since + motion.FADE - motion.WAIT))
            return start
        moves += [(n, ("came", what[1]), None, comes_up(body[n]))
                  for n, (what, _) in places.items()]
        # under the rows, not after them: scrolled to the last feature, a stale list still says
        # so; each one line whatever it says, so the rows stay where a click is read against them
        said = [terminal.cut(line, terminal.layout_width() - 2) for line in (
            _SWITCHES[str(checkout)]["error"] or ("" if features else "no features"
                                                  if features == [] else "asking for its features"),
            note) if line]
        if dry_run:
            terminal.frame(checkout.name, body + [terminal.styled("  " + line, "dim")
                                                  for line in said], "esc back")
            return
        full = terminal.keys("esc back", space="mark", enter=None)
        keys = (full if here and feature_switchable(features, here[1], column)
                else terminal.keys("esc back", space=None, enter=None))
        act, here, clicked, top = matrix_key(checkout.name, body, places, rows, here, top,
                                             "\n".join(said), keys, STIR, began=glides,
                                             going=None if glides is None else
                                             lambda: fetched() == began,
                                             clock=clock, moves=moves, placed=placed,
                                             room_keys=full, wake=hub.fd)
        column = column if clicked is None else clicked
        if act is None:
            if hub.drain() and flip is None:
                switches(checkout, 0)
            continue
        note = ""
        if act == "back":
            return
        if act in ("left", "right"):
            column = 1 if act == "right" else 0
        elif (act == "space" and here and flip is None
              and (row := feature_switchable(features, here[1], column))):
            flipped = (here[1], column, _feature_state(row)[2 + column])
            answered = []
            flip = Fetch(lambda feature=here[1], column=column, row=row, answered=answered:
                         features_flip(checkout, feature, column, row=row, answered=answered))


def past_offered(found):
    """Whether the past screen has a row, so `p` is a key and the key line offers it: a seat
    the owner stopped is among `found` (`closed`, `orch.ghost`)."""
    return any(session.get("closed") for session in found)


def closed_when(closed, now=None):
    """`closed`'s day and time: `today` `10:24`, `this week` `Sat 12:31`, `earlier` `20 Oct`."""
    at = time.localtime(closed)
    days = max(0, (datetime.date.fromtimestamp(time.time() if now is None else now)
                   - datetime.date.fromtimestamp(closed)).days)
    if days > 6:
        return "earlier", f"{at.tm_mday} {time.strftime('%b', at)}"
    return ("today", "yesterday", "this week")[min(days, 2)], time.strftime(
        "%a %H:%M" if days > 1 else "%H:%M", at)


def past_said(session):
    """What a past row opens: its first done line's first sentence, and its restart note."""
    done = (plan.first_done(session["name"]) or "").strip()
    return re.match(r".*?[.!?](?=\s|$)|.*", done)[0], session.get("restart") or ""


def past_body(past, at=None, room=None, said=None, now=None):
    """The past screen's (lines, places, moves, page, turns): `past` under the day each closed,
    `at` lit and opening its `said`, on its page of `room` lines; every row's `said` from a pipe."""
    width, stands = terminal.content_width(), orch.listed()
    rows = [(str(number), session["name"], orch.project_name(orch.checkout_of(
        session.get("repo"), stands=stands), ""), *closed_when(session["closed"], now),
        seat_progress(session["name"])) for number, session in past]
    num, name, project, clock = (max(terminal.cells(row[n]) for row in rows) for n in (0, 1, 2, 4))
    name, project = min(name, 24, width - (2 + num + 2)), min(project, width - 4)
    free = width - (2 + num + 2 + name + 2 + project + 6 + clock)
    # no room for a row on one line: what follows its name goes under it
    fold = free < max(len(f"{done} of {total}") if total else 7 for *_, (done, total) in rows)
    indent, under = " " * (2 + num + 2), width - (2 + num + 2)
    opened = {seat: terminal.wrap(sentence, under) + [
        terminal.styled(line, "dim") for line in terminal.wrap(restart, under)]
        for seat, (sentence, restart) in (said or {}).items()}
    lit, days, spans = not terminal.away(), {}, {}
    for number, seat, home, day, closed, (done, total) in rows:
        bar = (terminal.plan_bar(done, total, 0 if fold else free, 0, "done" if done == total
                                 else "idle") if total else terminal.styled("no plan", "dim"))
        head = "  " + _styled_cell(number, num, "dim", right=True) + "  " + _styled_cell(seat, name)
        tail = [_styled_cell(home, project, "dim"), bar + " " * max(0, free - terminal.cells(bar)),
                closed.rjust(clock)]
        block = ([head + "  " + "  ".join(tail)] if not fold else [head, *(
            "    " + line for line in packed([part.strip() for part in tail if part.strip()],
                                             "  ", width - 4))])
        block += [indent + line for line in opened.get(seat, [])] if at is None else []
        spans[seat] = line_at(block[0])
        days.setdefault(day, []).append([(terminal.highlight(line, mark=n == 0)
                                          if lit and seat == at else line, seat)
                                         for n, line in enumerate(block)])
    pages = project_pages([((terminal.styled(day, "bold"), None), blocks)
                           for day, blocks in days.items()],
                          # a page holds a heading and its row whatever the row opens
                          max(1 + max(len(block) for blocks in days.values() for block in blocks),
                              (room or sys.maxsize) - max(map(len, opened.values()), default=0)),
                          apart=False)
    page = next((n for n, lines in enumerate(pages) if any(seat == at for _, seat in lines)), 0)
    shown = pages[page]
    where = max((n for n, (_, seat) in enumerate(shown, 1) if seat == at), default=0)
    # under a card the row stays open, unlit: the card and its answers where they were
    told = opened.get(at, []) if where and not terminal.off_rows() else []
    shown = shown[:where] + [(terminal.highlight(indent + line, mark=False) if lit
                              else indent + line, at) for line in told] + shown[where:]
    moves = [(n, ("page",), page, motion.fading(line))
             for n, (line, _) in enumerate(shown)]
    moves += [(n, ("opened",), at, motion.fading(shown[n][0]))
              for n in range(where, where + len(told))]
    rowed = [n for n, (_, seat) in enumerate(shown) if seat and spans[seat]
             and (n == 0 or shown[n - 1][1] != seat)]
    moves += [(n, ("bar", shown[n][1]), None, lambda clock, row, since, _, line=shown[n][0],
               span=spans[shown[n][1]], began=after * motion.STAGGER: grow_line(
                   clock, row, line, span, lambda cells: motion.growing(cells, since + began),
                   (0, since + began, motion.GROW))) for after, n in enumerate(rowed)]
    return ([line for line, _ in shown],
            {n: (("row", seat), []) for n, (_, seat) in enumerate(shown) if seat},
            moves, page, [next((seat for _, seat in lines if seat), None) for lines in pages])


@terminal.clicks_its_own
def show_past(cfg, found, dry_run=False, keyboard=None):
    """`past sessions`, `p` (`past_body`): a digit, Enter or a click reopens one (`open_session`),
    `x` asks (`terminal.confirm`) before `remove_seat`.  A dry run draws it once."""
    with _HubWake() if terminal.taken() else nullcontext(_HubWake()) as hub:
        _past(cfg, found, dry_run, keyboard, hub)


def _past(cfg, found, dry_run, keyboard, hub):
    """show_past's screen, its seats read again on `hub`'s word, or no server each STIR no key is
    read: the server's read begun after the one drawn ended (`fresh_at`), else `orch.listing`."""
    here, clock, said, top, of = None, motion.Clock(page=True), {}, 0, {}
    fresh_at = time.monotonic()   # as with a removal or a listing here: no read begun before it
    for session in found:
        clock.touch(("bar", session["name"]))     # news once, as the screen opens
    while True:
        past = list(enumerate(sorted((session for session in found if session.get("closed")),
                                     key=lambda session: -session["closed"]), 1))
        if not past:
            return
        names = [session["name"] for _, session in past]
        if not terminal.taken():
            keys = "x remove   esc back"
            terminal.frame("past sessions", past_body(past, said={
                session["name"]: past_said(session) for _, session in past})[0], keys)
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
        keys = terminal.keys("x remove", "esc back", enter="reopen")
        here = here if here in names else names[0]
        was, of = of, {session["name"]: session for _, session in past}

        @look.one_look()                # the names each row's plan is read under, listed once
        def laid():
            """The rows at the terminal's size now, `here` lit on its page."""
            room = matrix_page([], {}, None, 0, [], keys, lead=page_mark(98, 99))[1]
            return past_body(past, here, room, said)
        with look.one_look():
            said = {name: said[name] if was.get(name) == seat else past_said(seat)  # made again
                    for name, seat in of.items()}   # once its seat reads changed; one gone, gone
            body, places, moves, page, turns = laid()
        first = page_mark(page, len(turns)) if len(turns) > 1 else None
        act, row, _column, top = matrix_key("past sessions", body, places,
                                            [("row", name) for name in names], ("row", here),
                                            top, "", keys, clock=clock, moves=moves, lead=first,
                                            timeout=None if hub.fd is not None else STIR,
                                            wake=hub.fd, ticks=True)
        top = top if row[1] == here else 0      # another row is another body, from its start
        here = row[1]
        if act in (None, "tick"):   # a resize, the pointer, news or a tick: drawn again
            if hub.drain() or act:    # news, or with no server a STIR no key was read: read again
                got = warm.latest_stamped(CODE, wait=_hub_wait())
                if got is not None and got[1] > fresh_at:
                    (found, _), fresh_at = got
                else:
                    with suppress(config.Error, OSError):    # one that fails: as it was
                        found, fresh_at = orch.listing(), time.monotonic()
            continue
        if act == "back":
            return
        if act in ("left", "right"):
            here = turned(turns, page, here, 1 if act == "right" else -1)
            continue
        if act.isdecimal() and act.isascii() and 0 < int(act) * 10 <= len(past):
            more = terminal.read_key(0.5)      # 1 then 2 within half a second is row 12
            act += more.char if more and more.name == "char" and more.char.isdecimal() else ""
        if act == "enter" or act.isdecimal() and act.isascii() and 1 <= int(act) <= len(past):
            open_session(cfg, past[names.index(here) if act == "enter" else int(act) - 1][1],
                         dry_run, keyboard=keyboard,
                         starting=lambda: terminal.doing("past sessions · starting"))
            return
        if act == "x" and not terminal.unseen():     # unseen, it only brings the highlight back
            leaving = []

            def around(card, keys):
                # the rows laid out anew, a resize's; in what a frame holds unscrolled at this
                # height (`terminal.written` ends in a newline), the card to its answers, its top
                # giving way where that is too little, then the rows round it in what is left;
                # none where the answers are not
                holds = terminal.height() - 4 - len(terminal.key_line(keys))
                if holds < 2:
                    return None
                body, places = laid()[:2]
                mine = [line for line, (row, _) in places.items() if row == ("row", here)]
                at = max(mine) + 1
                lines, skip = body[:at] + card + body[at:], max(0, at + len(card) - 1 - holds)
                leaving[:] = range(3 + max(0, min(mine) - skip),
                                   3 + min(holds, at + len(card) - skip))
                return framed(clock, "past sessions", lines[skip:skip + holds], at - skip, card,
                              keys, page_places(places, skip, at - skip))
            if asking(clock, around)(f"Remove {here} from past sessions?",
                                     "It can no longer be reopened.", "Remove"):
                fade_out(clock, leaving)
                clock.forget()        # another screen: the page back from it is drawn as it is
                waited(lambda: remove_seat(here, dry_run), "past sessions",
                       doing=f"removing {here}", back=False)
                found = [session for session in found if session["name"] != here]
                fresh_at = time.monotonic()


def remove_seat(name, dry_run):
    """The past screen's `x`: the owner's, as `stop` on the main screen is, so the seat a
    menu was started in refuses no other seat's removal; a refusal waits there as a notice.  What
    it did is printed where the screen is read a line at a time, never over one the keyboard
    holds."""
    said = subprocess.DEVNULL if terminal.taken() else None
    subprocess.run(teardown(name, dry_run, forget=True), cwd=config.REPO, env=config.owner_env(),
                   stdin=subprocess.DEVNULL, stdout=said, stderr=said)


def page_mark(page, pages, arrows=True, needs=(False, False), fixed=False):
    """Where the owner is, `←  2 / 3  →`, for the key line to lead the keys with, wrapped with
    them as one more item: each arrow a key a click turns the page with, amber where a seat that
    needs the owner is that way (`needs`, back and on), the place between them none.  From a
    pipe, which turns pages with `j` and `k`, the place alone, `2 / 3`.  On main the number's
    width is fixed so the keys wrap the same way on every page."""
    arrow, ahead = ("←", "→") if terminal.utf8() else ("<", ">")
    tone = ["amber" if need else "dim" for need in needs]
    digits = len(str(pages)) if fixed else 0
    return (
        f"{terminal.styled(arrow, tone[0])}  {page + 1:{digits}} / {pages}  "
        f"{terminal.styled(ahead, tone[1])}" if arrows else f"{page + 1} / {pages}")


def turned(turns, page, cursor, step):
    """Where ← (`step` -1) or → (1) takes the highlight from `page`: to the first thing it can
    rest on (`turns`, each page's) of the nearest page that way holding one, passing a page
    with none -- only a heading, or the rest of a tall seat; else it stays on `cursor`."""
    ahead = range(page + step, len(turns) if step > 0 else -1, step)
    return next((turns[n] for n in ahead if turns[n] is not None), cursor)


def pressed(key, drawn, found):
    """What one `terminal.Key` asks of the main screen, in the line menu's own words.

    Enter is the highlighted seat's number, and a click on any line of a seat is that seat's;
    on a project's heading either is that project's checkout, whose switches it opens, and on a
    meter that meter, ("usage", subscription).
    A click on one of the row's options, or Space or Enter while it is lit, is that option.
    A click on the key line is the key of the item under it, `⏎ open` being Enter; Esc, a click
    on `esc leave` and a keyboard that is gone are ESC, which leaves; a character is itself;
    anything else is "", which asks for nothing.  `drawn` is the layout on the screen when the
    key was read, so a click lands where he saw, and `found` the seats now, so a seat is
    opened by the number it has now.
    """
    numbers = {session["name"]: str(number) for number, session in enumerate(found, 1)}

    def opens(name):
        return name if isinstance(name, (Path, tuple)) else numbers.get(name, "")
    if key.name == "click":
        spot = terminal.under(key, drawn["spots"])
        if spot.what is not None:
            return spot.cell if isinstance(spot.cell, str) else opens(spot.what)
        item = spot.cell or ""
        if item not in ("⏎", "enter", "␣", "space", "esc"):
            return item if len(item) == 1 else ""
        key = terminal.Key({"⏎": "enter", "␣": "space"}.get(item, item))
    if drawn.get("option") and key.name in ("enter", "space"):
        return drawn["option"]
    if key.name == "enter":
        return opens(drawn["cursor"])
    if key.name in ("esc", "eof"):
        return terminal.ESC
    return key.char if key.name == "char" else ""


def mark_seat(live, shown, option):
    """That mark among the lit row's options turned: its seat's record written, and the row saying
    so from the next draw on, its cells blinking as any press's do; else why it could not be."""
    try:
        live.put(shown["cursor"], seat_options.press(shown["offers"], option))
    except (config.Error, OSError) as exc:
        return f"{option}: {exc}"
    if option == "pause":
        live.decide(shown["cursor"])      # its word follows
    blink([(row, first, last) for row, (_, cells, *_) in shown["spots"].items()
           for first, last, cell, *_ in cells if cell == option])


def loop(cfg, client=False, dry_run=False, said=()):
    """The menu until Esc, or from a pipe until an empty line or the end of input.

    Read a line at a time, `j` and `k` turn the pages of a list
    longer than the screen, and a number is answered from whichever page is up.

    The main screen is live: the read waits at most TICK seconds, and a wait that ends with
    nothing typed draws again, so the clock, the seat rows, the counts on the top line and the
    usage stay true in front of whoever left it open -- and it ends within STIR of any seat's
    record, the usage cache or config.toml changing, so a row never says for longer what its bar
    or the config no longer does, a run at rest aside (`Live.watch`, `Live.configure`).  Nothing
    is read between a key and its frame: the seats, their runs and their rows are read once
    before the first draw, then in `Live`'s thread -- on the clock, after a key
    that did more than move the highlight, and within STIR of a record changing -- and every
    draw is what the last read left, drawn again when the next one lands.  While the owner is in
    a seat it opened, or on the screen that opens one, nothing is read but by the pass a seat
    listed was still owed (`Live.away`), and back, the menu is drawn at once as it was and read
    again behind it, what changed meanwhile coming in as news (`Live.back`).  The clock and those
    keys have every seat looked at again as well, in a thread of its own (`Live.look`), so no
    seat's capture holds up a read or a draw: the first draw is the records as they stand, and
    a look landing has them read and drawn again.  The first draw's meters are the cache's, and
    the probe that follows it runs in a thread and asks for one more draw when it lands.
    `said`, what `main` had to say before, is the first notice.
    Nothing here waits on an adapter, and a key typed during a draw is read by the next wait.
    Between draws the working seats' dots breathe, and what changed since the draw before moves
    once, a frame whenever the clock says one is due and no key is waiting (`moving`), so a key
    is read within a frame of being pressed.  A key that opens another screen, a notice and a
    resize have the clock forget what it saw, so the menu after them replays nothing.

    On a terminal the menu has the keyboard (`terminal.Keyboard`) and there are no lines: a
    key acts the moment it is pressed.  One seat row is highlighted; ↑/↓, k/j and the wheel
    move it and the page up follows it; Enter opens it.  A click on a row opens that seat and
    a click on the key line does what its key does, each once the button is up; the pointer
    on a row moves the highlight there, and on a key-line item lights it (`draw`).  ↑ past the
    first seat, or from under the grid with none, reaches the meters, and Enter or a click on
    one opens its row on `Subscriptions` (config_subscriptions), the highlight on it back from
    there.  A digit waits half a second for a second one, a resize or not; any other key, or a
    click, opens the seat at once and is spent, or it would act on the menu the owner comes back
    to, whenever that is.  The highlight is the seat's name, so it stays on its seat whatever
    comes or goes above it, and a meter's its subscription's.  A key that does nothing here is let go without a word, `i` among them, and
    every key that does something gives the terminal back
    before it does it -- but the row's options, `c` and `n`, read with the keys on the screen the
    menu has: `stop` closes a done seat at once and
    otherwise asks `Keep` or `Stop` under that seat's row, Enter or a click answering and Esc
    keeping it; `p` opens the past
    screen (`show_past`) on the same keys, and is a key only while the key line offers it
    (`past_offered`).  Esc, and a click
    on `esc leave`, leaves at once, whatever a thread is doing (`Live.close`); `q` is no key.

    A test driving this mocks `wait_key` beside `read`: the real wait selects on stdin, and a
    stdin that never delivers EOF redraws forever instead of finishing.  It leaves `Live`'s
    probe unstarted: its thread calls `usage.collect` after the test's mock is gone.
    """
    restarted = "AK_MENU_CURSOR" in os.environ    # by the exec below: the same screen, on new code
    cursor = restored(os.environ.pop("AK_MENU_CURSOR", ""))
    page = int(os.environ.pop("AK_MENU_PAGE", 0))      # a heading is on more than one
    look, updating, updated = False, None, False
    pointing = False                      # the highlight is where the owner points (`draw`)
    option = None                         # the lit row's option it is on, None the row itself
    updates = []                         # this loop's inbox, independent of the usage/read worker
    start_update = not dry_run
    last = [[], None]                     # what the last read left: the seats and their groups
    clock = motion.Clock()                # what moves between draws: the dots, news
    clock.grows = {} if restarted else None     # nothing opened, so no line grows in again
    with closing(Live(cfg)) as live, closing(terminal.Keyboard()) as keyboard:
        live.said.extend(said)
        if keyboard.take():
            terminal.sense()              # true colour and the background, once, before a draw
        live.watch(last)                  # read once, now: the first draw has nothing else
        back = orch.MENU_ENV in os.environ    # back from a seat, or the screen that opens one
        left = None                       # the seat Ctrl-b m left, till a read has it or a key comes
        wanted = ""                       # ... and the word clicked on its bar, till it is answered
        newborn = None                    # the seat `n` is typing the name of (`born`)
        framed = False                    # the last wait read no key: its frame is still up
        came = set()                      # the seats that arrived alone, while on the page
        stood = []                        # the seats in screen order, as drawn last
        while True:
            live.configure()              # what `c` here saved, drawn at once
            cfg = live.cfg
            if back:
                if newborn is None and not dry_run:
                    left, wanted = orch.left_seat()
                if wanted == "models":    # its own page, then the seat again
                    show_config(dry_run, keyboard, left)
                    live.away()
                    open_session(cfg, {"name": left}, dry_run, keyboard=keyboard)
                    continue
                live.back()               # drawn as the last read left it, read behind it
                clock.forget()            # drawn anew: nothing it drew before fades or replays
                back = False
            elif look:
                live.ask(look=True)       # read and looked at again, off the draw
            # a seat being named keeps its row: notices and new code wait for it to go
            messages = orch.job_notices() + live.heard() if newborn is None else []
            if updates and newborn is None:
                news = updates.pop(0)
                if "progress" in news:
                    updating = news["progress"]
                else:
                    updating, updated = None, news.get("moved", False)
                    messages += news.get("lines", [])
            if messages:
                keyboard.take()           # a notice is a sub-screen of the menu's (`pause`)
                show_notices(messages)
                clock.forget()            # and the menu it comes back to replays nothing
                pointing, option = False, None
            # new code under an open menu, the tick's above all, draws it from here on, once
            # the menu's own update, whose install follows its swap, has said how it went; over a
            # frame the terminal holds till the next one, so back from a seat or a notice the
            # list comes up first, and no key is cut short; and so does reads stopping, once the
            # tick's log says why (`Live.stuck`)
            stuck = live.stuck()
            if (framed and not messages and newborn is None
                    and (stuck or updated or (updated is False and update.outdated()))):
                if stuck:
                    tidy_log(live.say)(stuck)
                handing = {**(warm.hand_on(last, CODE) if last[1] else {}),
                           **terminal.hand_on(), **live.hand_on()}
                live.close()
                keyboard.give(held=True)
                sys.stdout.flush()
                here = cursor[1] if isinstance(cursor, tuple) else cursor     # `restored` reads it
                os.execve(sys.executable, [sys.executable, *sys.argv], {
                    **os.environ, **handing, "AK_MENU_PAGE": str(page),
                    "AK_MENU_CURSOR": json.dumps(here or "", default=str)})
            found, groups = last          # after any notice: what changed under it is drawn as is
            if left in (info["name"] for info in (groups or [(), ()])[1]):
                cursor, pointing, left = left, True, None    # its row, as if pointed at
                option = "stop" if wanted in ("stop", "close") else None
            past = past_offered(found)
            actions = ("n", "c", "stop") + ("p",) * past
            drawn = {} if keyboard.take() else None
            if drawn is not None and terminal.follow(ask=framed):
                clock.forget()
            names = [name for _, name in listed_seats(groups[0])] if groups else stood
            if isinstance(cursor, str) and cursor not in names:
                try:
                    now = config.resolve_session(cursor)
                except config.Error:
                    now = None            # no record says it was renamed: it ended
                if now in names:
                    cursor = now          # the same seat under its new name, wherever it stands
                elif names and cursor in stood:
                    # its seat ended: on what stands in its place, never the top
                    cursor, option = names[min(stood.index(cursor), len(names) - 1)], None
            stood = names
            if (framed and shown and groups and drawn is not None and not messages
                    and not newborn and clock.up):
                drew, seats = shown["seats"], listed_seats(groups[0])
                if gone := alone(seats, drew):    # the screen up's rows: none laid out
                    _, gone = gone
                    fade_out(clock, shown["leaving"].get(gone, ()))
                if arrived := alone(drew, seats):
                    _, arrived = arrived
                    came.add(arrived)
                    clock.touch(("came", arrived))    # news: its rows come up where it lands
            listed = (KEYS if drawn is None else BORN_KEYS if newborn
                      else terminal.keys(KEYS, enter="open"))
            where = draw(cfg, found, listed, page, BORN if newborn else cursor, drawn,
                         look=False, groups=born_groups(groups, newborn) if newborn
                         else groups, clock=clock, updating=updating, pointing=pointing,
                         came=came, option=option)
            # one off the page, gone or turned from, is no news again: its touch is stale, and it
            # is there at once whenever it is shown
            came &= {what for what, *_ in (drawn or {}).get("spots", {}).values()}
            if not newborn:               # not the born row's page or highlight, so Esc comes back
                page, pages = where
                if drawn:
                    cursor, pointing = drawn["cursor"], drawn["pointing"]
                    option = drawn.get("option")
            if start_update:
                update_first(live, updates=updates)    # detached, after the first frame
                start_update, updated = False, None    # None until it says how it went
            live.probe()                  # after the draw, never before it: the cache is enough
            if not dry_run:               # it starts nothing
                live.connect_hub()        # so is the warm server's last read, till it is heard
            if wanted and option == "stop" and left is None:       # clicked on its bar, its row lit
                key, shown = "stop", drawn
            else:
                key, shown = moving(clock, live.wake_fds(),
                                    timeout=0 if updates and newborn is None else TICK), drawn
            framed = key is None
            if key is None:
                # the wait ended on the clock, which looks again, or on news already written down
                news = live.drain()
                if live.drain_hub():
                    live.apply_hub()
                    news = True
                look = not news
                continue
            look, left, inside, wanted = True, None, key == "stop" and wanted, ""
            if newborn is not None and isinstance(key, terminal.Key):
                if key.name != "point":   # a key ends its row's coming up on its last frame
                    clock.settle()
                act, look = born_key(newborn, key, shown), False
                if act == "models":
                    back = True           # the models screen, drawn where the menu was
                    live.away()
                    act = "start" if born_models(newborn, keyboard) else act
                if act == "back":
                    if shown and clock.size == (terminal.width(), terminal.height()):
                        fade_out(clock, shown["leaving"].get(BORN, ()))
                    clock.forget()        # the list back is drawn as it is, highlight at rest
                    newborn = None
                elif act == "start" and not born_refusal(newborn):
                    # while the seat is made, no key read
                    if dry_run:
                        keyboard.give()   # it only says what it would start
                    elif terminal.follow() or back:   # new shades or back from models: drawn anew
                        draw(cfg, found, listed, page, BORN, {}, look=False,
                             groups=born_groups(groups, newborn), updating=updating,
                             pointing=pointing, doing="starting")
                    else:
                        terminal.doing("starting", shown["titled"])
                    made, newborn, back, pointing = newborn, None, True, False   # the seat opens
                    live.away()
                    try:
                        name = start_born(made, dry_run, keyboard)
                    except config.Error as exc:
                        name = None
                        if not dry_run:
                            keyboard.take()   # given to a harness that could not take it
                        pause(f"new session: {exc}")
                    if name is _CANCELLED:
                        name, newborn = None, made    # back on its row, as it was
                    cursor = name or cursor
                    if made["said"]:
                        newborn = made    # back on its row, which says why nothing started
                if act != "gone":
                    continue
                newborn = None            # a keyboard that is gone leaves, as Esc on the menu
            if isinstance(key, terminal.Key):
                order = drawn["order"]
                if key.name == "point":
                    spot = terminal.under(key, shown["spots"])
                    cursor, pointing, option = spot.what or cursor, spot.what is not None, None
                    look = False          # the highlight moves over what is in hand
                    continue
                if terminal.step(key):
                    if key.name.startswith("wheel"):  # a swipe stops at the seats' end, or the
                        order = [name for name in order        # meters': a key goes on past
                                 if isinstance(name, tuple) == isinstance(cursor, tuple)]
                    if order:     # with no seat highlighted, from under the meters
                        cursor = terminal.moved(cursor, order, shown["spots"].values(),
                                                terminal.step(key)) or cursor
                        if isinstance(cursor, Path):
                            page = 0      # a heading stepped to is the one on its first page
                    look, pointing, option = False, True, None   # it moves over what is in hand
                    continue
                # ← and → go along the row's options, else turn the page, as a click on an arrow does
                turn = ({"←": -1, "<": -1, "→": 1, ">": 1}.get(pressed(key, shown, found), 0)
                        if key.name == "click" else {"left": -1, "right": 1}.get(key.name, 0))
                if turn:
                    look, at = False, seat_options.ALONG.index(option) + turn
                    if key.name != "click" and isinstance(cursor, tuple):      # on a meter
                        cursor = terminal.moved(cursor, order, shown["spots"].values(), along=turn)
                    elif (key.name != "click" and shown["offers"] and (pointing or pages == 1)
                            and 0 <= at < len(seat_options.ALONG)):
                        option, pointing = seat_options.ALONG[at], True
                    elif there := turned(shown.get("turns") or [], page, None, turn):
                        page, cursor = shown["turns"].index(there), there
                        option, pointing = None, False
                    continue
                typed, key = key, pressed(key, shown, found)
                if key in seat_options.OPTIONS:
                    cursor, option, pointing = shown["cursor"], key, True
                    if key == "models":
                        clock.forget()
                        show_config(dry_run, keyboard, cursor)
                    elif key != "stop" and not dry_run and (
                            refused := mark_seat(live, shown, key)):
                        clock.forget()
                        pause(refused)
                    if key != "stop":
                        continue
                if (typed.name == "char" and len(key) == 1 and "1" <= key <= "9"
                        and int(key) * 10 <= len(found)):
                    # 1 then 2 within half a second is seat 12, whatever asks for a draw between
                    more, until = None, time.monotonic() + 0.5
                    while more is None and time.monotonic() < until:
                        more = moving(clock, timeout=until - time.monotonic())
                        pointed = more is not None and more.name == "point"
                        if pointed:                                      # cuts no wait short
                            spot, more = terminal.under(more, drawn["spots"]), None
                            cursor, pointing = spot.what or cursor, spot.what is not None
                        if more is None and time.monotonic() < until:
                            # a resize or the pointer: drawn anew, so the dots breathe on where
                            # they now are
                            if terminal.follow(ask=not pointed):
                                clock.forget()
                            page, pages = draw(cfg, found, listed, page, cursor, drawn,
                                               look=False, groups=groups, clock=clock,
                                               updating=updating, pointing=pointing)
                            pointing = drawn["pointing"]
                    if isinstance(more, terminal.Key) and "0" <= more.char[:1] <= "9":
                        key += more.char
                # whatever the key opens, the menu back replays nothing; the digit wait before
                # it is still the menu, where the highlight fades as anywhere on it, and so is
                # the card `stop` asks on, the key ending what moves as one does on a page
                if key == "stop":
                    clock.settle()
                else:
                    clock.forget()
                if isinstance(key, Path):
                    cursor = key              # the heading, highlighted when he is back
                    show_features(key, dry_run)    # read with the keys, on the screen the menu has
                    continue
                if isinstance(key, tuple):
                    if metered(key[1], usage_rows(cfg)) is None:
                        continue              # its login went while a digit waited
                    cursor = key              # the meter, highlighted again back from it
                    # a save it refused, in a notice: this screen has no line under it for one
                    note = config_subscriptions(cfg, keyboard, key[1])
                    if note:
                        pause(note)
                    continue
                key = key.lower()
                if key.isdecimal() and key.isascii() and 1 <= int(key) <= len(found):
                    cursor = found[int(key) - 1]["name"]   # and highlighted when he is back
                elif not terminal.is_esc(key) and key not in actions:
                    continue
            if not key or terminal.is_esc(key):
                return 0          # Esc leaves the menu; from a pipe an empty line or its end
            if terminal.is_sequence(key):
                continue          # an arrow key is neither Esc nor a key: draw again, silently
            key = key.lower()
            if key != "stop":
                option = None         # what a key opens leaves none lit on the way back
            # its row is typed on the menu, which Esc gives back as it was, any line open
            if key == "n" and drawn is not None and cfg:
                try:
                    newborn = born(found)     # typed where it will be
                    clock.touch(("born",))    # news: its row comes up
                except Back:
                    pass
                except config.Error as exc:
                    pause(f"new session: {exc}")
                continue
            pointing = key == "stop"      # another opens something: the menu back opens no line
            if key == "stop" and drawn is not None:
                # the lit row's seat: a done one closes at once, any other is asked under its row;
                # which, its bar said where the word was clicked there
                if (inside or shown["offers"]["word"]) not in ("close", "done"):
                    # its runs are counted off the draw, so the card is up at once whatever
                    # the disk; one counted within a frame is simply had, a later one drawn in,
                    # the header's rule gliding till then as every wait's does
                    runs, counted = Fetch(lambda: len(transitions.seat_runs(cursor))), [False]
                    runs.join(motion.FRAME)

                    def means():      # the count once its thread is done, so card and rule agree
                        counted[0] = not runs.is_alive()
                        return stop_means(runs.got.get("answer") if counted[0] else None)

                    def around(card, keys):   # the menu around the card, drawn again on a resize
                        draw(cfg, found, keys, page, cursor, drawn, ask=(cursor, card),
                             look=False, groups=groups, clock=clock,
                             fetched=None if counted[0] else runs.began)
                        return drawn["ask"]
                    ask = asking(clock, around, lambda: None if counted[0] else runs.is_alive)
                    if not ask(STOP_ASK.format(cursor), means, "Stop"):
                        if inside:        # kept: the seat again
                            back = True
                            live.away()
                            open_session(cfg, {"name": cursor}, dry_run, keyboard=keyboard)
                        continue          # kept: the menu as it was, its option lit
                stop_behind(cursor, dry_run)
                # on to the seat that takes its place, or the last one's neighbour
                names = [name for _, name in shown["seats"]]
                at = names.index(cursor)
                cursor = (names[at + 1:at + 2] or names[at - 1:at] or [cursor])[0]
                pointing, option = False, None
                continue
            if not key.isdigit() and key not in ("c", "n", "p", "r"):
                keyboard.give()           # whatever the key opens has the terminal as it was,
                                          # a seat as `open_session` gives it
            if key.isdigit() or key in ("n", "p"):
                back = True               # each can hand the owner a seat, where nothing is read
                live.away()
            if key.isdigit():
                if 1 <= int(key) <= len(found):
                    open_session(cfg, found[int(key) - 1], dry_run, keyboard=keyboard,
                                 entered=live.entered,
                                 starting=lambda: terminal.doing("starting", drawn["titled"]))
                else:
                    pause(f"no session {key}")
            elif key == "n":
                try:
                    new_session(cfg, dry_run, keyboard, found)
                except config.Error as exc:
                    pause(f"new session: {exc}")
            elif key == "c":
                show_config(dry_run, keyboard)       # read with the keys
            elif key == "p" and past:
                show_past(cfg, found, dry_run, keyboard)    # read with the keys
            elif key in ("j", "k") and pages > 1:
                page = (page + (1 if key == "j" else -1)) % pages
            elif key:
                pause(f"not a key: {key!r}", KEYS)


# --- on a client ------------------------------------------------------------


def client(alias, dry_run, hops, options=()):
    """The menu of the home at `alias`, over ssh given `options` first, told by one `--client` a
    hop how many hops it is reached over: a client's client goes no further (`main`)."""
    cmd = ["ssh", *options, "-t", alias, "ak", *["--client"] * hops]
    if dry_run:
        print(f"would run {shlex.join(cmd)}")
        return 0
    try:
        return subprocess.run(cmd).returncode
    except OSError as exc:
        raise config.Error(f"cannot run ssh: {exc}")


ANSWERS = 10    # seconds a client's home has to name its takers, and each menu's ssh to connect


def client_menu(home):
    """A client's own menu: its home's, and where ssh reached no machine there (its exit 255,
    which a connection broken midway exits too), that of the first ssh reaches of the machines
    the home last named as taking over from it (`takers`), in their order, else 255.  Where it
    named any, each ssh, the home's too, has ANSWERS seconds to connect: a home without power
    refuses nothing, and ssh waits on it as long as the system lets it, over a minute on a Mac.
    A home that answered is asked again whom it names, within ANSWERS, connecting included: a
    slower one leaves the older list.  The menu exits as the hop did, whatever the asking meets."""
    names = takers.read()       # before the hop, which writes none where it exits 255
    options = ["-o", f"ConnectTimeout={ANSWERS}"] if names else []
    code = client(home, False, 1, options)
    if code != 255:
        try:
            asked = subprocess.run(standby._home(home, "--takers"), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   timeout=ANSWERS)
            if asked.returncode == 0:
                takers.write(asked.stdout)
        except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt):
            pass        # the list as it was, a Ctrl-C on a slow home's answer among them
        return code
    for name in names:
        if (code := client(name, False, 1, options)) != 255:
            break
    return code


def update_first(live=None, updates=None):
    """Check and update in a detached process; a client's ssh starts without waiting for it.

    The child has no terminal and keeps going after Esc. Only the main loop reads its messages,
    so an open sub-screen keeps its keys and drafts until the owner comes back. A worktree's
    menu never updates the live checkout under it, as with the tick (update.go_live).  With
    `live`, a result always comes, from an update that never started too: the menu hears it out
    before new code restarts it (`loop`).
    """
    updates = [] if updates is None else updates
    def result(*lines):             # the main screen clears progress through this completion path
        if live:
            updates.append({"moved": False, "lines": list(lines)})
            live._wake()
    if update.agentkit_dir().resolve() != config.REPO:
        return result()
    try:
        proc = subprocess.Popen([sys.executable, "-m", "agentkit.update", "--agentkit"],
                                cwd=config.REPO, env=owner.unmarked(config.child_env()),
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE if live else subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                start_new_session=True)
    except OSError as exc:
        return result(f"update: {exc}")
    if live:
        def hear():
            ended = False
            with proc.stdout:
                for line in proc.stdout:
                    news = json.loads(line)
                    ended = "moved" in news
                    updates.append(news)
                    live._wake()
            code = proc.wait()
            if not ended:
                result(f"update: agentkit update exited {code} without a result")
        threading.Thread(target=hear, daemon=True).start()
    return proc


def main(argv):
    """The menu. A client's update starts detached before ssh; the server's starts behind the
    first frame (update_first). A dry run starts none.

    A client's `--client` is another client's menu passing through, the old home's after a
    standby took over: it goes on to this machine's home, once, saying so with `--client` twice,
    before any of this machine's own: its bridge, its config's lock, its slice, its update (a
    standby follows its home by its passes).  Twice, a client goes no further, so two records
    naming each other never chain ssh sessions.
    """
    if command_help.show("attach", argv):
        return 0
    flags = dict.fromkeys(("--client", "--dry-run"), 0)
    for arg in argv:
        if arg not in flags:
            config.migrate_policy()     # as bin/ak renames before any other command's refusal
            raise config.Error(f"{USAGE}  (got {arg!r})")
        flags[arg] += 1
    home = config.server_alias()
    if home and flags["--client"] > 1:
        print(f"this machine is a client of {machines.label(home)} and opens no menu for another client")
        return 1
    if home and flags["--client"]:
        return client(home, flags["--dry-run"], 2)
    terminal.screens()
    if not flags["--dry-run"]:
        from . import macbridge
        macbridge.start_background()
    from .pause import stands_still     # by name: this module's own `pause` is a notice
    # The menu that would open here says ak stands still before the config's and the state's
    # locks and the seats' tmux server, which a frozen slice may hold for good; past that, old
    # config names are renamed, as bin/ak does before every other command.
    if not home and (still := stands_still()):
        print(still)
        return 1
    config.migrate_policy()
    if home and flags["--dry-run"]:
        return client(home, True, 1)
    if home:
        update_first()
        return client_menu(home)
    from . import watch
    messages = []     # a dry run's are what it would do, for the owner to read
    watch.resume_after_boot(config.load(), dry_run=flags["--dry-run"], log=messages.append
                            if flags["--dry-run"] else tidy_log(messages.append))
    return loop(config.load(), flags["--client"], flags["--dry-run"], messages)
