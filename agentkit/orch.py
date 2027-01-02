"""Orchestrator seats: named tmux sessions, on whichever harness the model names.

`ak orch` starts or reattaches a seat.  A seat is named by the user -- `ak orch <name>`, or a
rename -- because the name is what the menu, the status bar and every Discord message call it.
The menu's `n` and a bare `ak orch` ask first; Enter leaves a `new` placeholder for the
orchestrator to name once it knows the work.  `ak attach` and a bare `ak` are the menu.

The seats live on a tmux server of agentkit's own (`tmux -L agentkit`), never the user's default
one: nothing the toolkit configures leaks into another tmux user's server, and a test cannot
reach it at all.  Seats started before that server existed are still listed, from the default
server, as `legacy`, and are attached where they are.

The session is tmux's, so it outlives the connection that made it -- and, with `remain-on-exit`,
the orchestrator process too: a harness that ends without ak ending it -- the owner's `/exit`, a
crash, a kill -- comes back in the same pane within seconds, on its own conversation
(`cmd_ended`).  One that ended inside its warm-up, or in a seat the owner closed, leaves the
seat standing, marked `exited`, its pane saying how to open it: its number resumes its owned
conversation or starts fresh in the same pane. A detached, exited seat is retired automatically
after a week. Live and attached seats, and seats with unfinished run evidence, stay until
`ak orch stop` (the menu's `stop`).

Every seat agentkit starts is dressed on the way up: a two-line status bar (statusbar.py) saying
which it is, what it is doing, and its buttons, and `Ctrl-b m` bound to go back to
the menu (`menu_key`).
"""

import atexit
import contextvars
import difflib
import errno
import fcntl
import fnmatch
import hashlib
import io
import json
import marshal
import math
import os
import pwd
import re
import secrets
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter, deque
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout, suppress
from datetime import datetime
from functools import partial
from pathlib import Path

from . import aside_editor, command_help, config, gitcall, guard, history, host, live_sync, look, open_runs, owner, plan, retention, role_choices, staffing, suite_times, terminal, transitions, update, usage, versions
from . import record as run_record
from .harness import (
    LAUNCH_KEYS, LAUNCHER, claims, entries, input_receipt, load as harness_plugin, one_read, unread)

# tmux refuses a client message past 16 KiB, its header included ("command too long"): the most
# one call's words may hold, with room left for that header
TMUX_MESSAGE = 15 * 1024
TMUX_CEILING = 15          # seconds: tmux answers in milliseconds, so one silent this long never will
MARK = "@ak_orch"          # the tmux session option that says agentkit opened this seat
PANE_OPTION = "@ak_harness_pane"  # the pane our launch created, independent of the active window
INPUT_TTY_OPTION = "@ak_input_tty"   # the current harness wrapper's inner tty, reset on respawn
SOCKET_ENV = "AGENTKIT_TMUX_SOCKET"   # the test suite's way to a server of its own
SOCKET = "agentkit"        # the toolkit's own tmux server, never the user's default one
JOBS = "-jobs"             # appended to it: the server the background jobs run on
SLICE = "agentkit.slice"   # the user systemd slice every agent process is started inside
SEATS_SLICE = "agentkit-seats.slice"  # seats yield CPU and I/O to runs
RUNS_SLICE = "agentkit-runs.slice"    # the lander takes priority within the runs
NO_SLICE = "no slice (no user systemd manager)"   # ... on a host that has no manager to ask
SLICE_WAIT = 30            # how long `systemd-run` has to say whether it took a unit
NO_SUCH_UNIT = 5           # what `systemctl` answers about a unit it was never given
# What a placed launch writes before it becomes the work: the pid `exec` hands over, in a
# file named after the unit.  The mark is the evidence that the work started at all.
WITNESS = 'printf %s "$$" >"$0"; exec "$@"'
MANAGER_SOCKET = "systemd/private"   # what a running `systemd --user` leaves in $XDG_RUNTIME_DIR
# The record keys that say nobody is in this seat any more: its process is gone, however it
# went, and its number is the way back into the conversation it left behind.
CLOSED = ("exited", "resumable", "restart")
NAME_CAP = 40              # a session name the menu, the status bar and a phone can all show
SEEN_EVERY = 300           # how often a live seat's record is stamped with the time
CANNOT_PIN = 3             # the adapter's answer when its TUI cannot be told a conversation id
MENU_KEY = "m"             # Ctrl-b m inside a seat: back to the main screen (`menu_key`)
MENU_ENV = "AK_MENU"       # set for a client a main screen attached, and for one that became one
LEFT = "@ak_left"          # with a terminal's path: the seat the key was last pressed in there
# The one line a seat's pane shows where it stays dead, in place of tmux's `Pane is dead`
WAY_BACK = f"The harness ended. To open it again: Ctrl-b {MENU_KEY}, then this seat's number."
# The size a seat stays at while nobody is attached, where tmux's own is 80x24.  A harness's input
# box can scroll a draft taller than it: one that shows half the pane's rows less five shows 7 of
# the 11 rows ak's longest line (`watch.longest()`) takes on 80x24, and ak then has to know its
# line from its last rows before it presses Enter; here the line takes 4 of 20 (measured 25 Nov
# 2026).  A client attached sizes the window to itself; when the last client leaves a seat,
# `hook_options` puts its windows back to this size and unsets `window-size` so the next client
# sizes them to itself again.
SEAT_SIZE = "240x50"
UPDATE_JOB = "update"      # the tmux session an update runs in, on the jobs server
UPDATE_RESULT = "update-result"   # where it leaves the one line the menu shows when it is done
NOTICES = "notices"        # the lines other jobs leave the menu (`leave_notice`), a stop's refusal
AGENT_LOOK_EVERY = 10      # how long one reading of the process table answers for every pane
# The programs that run a script they are handed, which may be a harness (`node .../bin/codex`),
# each by its own option grammar: what starts an option, the short letters and long options
# that take the next word as their argument, and those after which there is no script file at
# all -- a command string, stdin, a module -- so no word that follows names what runs.
INTERPRETERS = (
    (re.compile(r"(?:ba|da|z|k|mk)?sh"), "-+", "oO", ("--rcfile", "--init-file"), "cs", ()),
    (re.compile(r"python[0-9.]*"), "-", "WX", ("--check-hash-based-pycs",), "cm", ()),
    (re.compile(r"node(?:js)?"), "-", "rC",
     ("--require", "--import", "--loader", "--experimental-loader", "--conditions",
      "--input-type", "--title", "--inspect-port", "--env-file"), "ep", ("--eval", "--print")),
)
_MANAGER = {}              # whether this host has a user systemd manager, asked once
_OOM_POLICY = {}           # whether its scopes take OOMPolicy=continue, asked once too,
_OOM_POLICY_LOCK = threading.Lock()   # ... however many of a job's threads launch at once
_SLICE = {}                # ... and what its slice says about itself, for the same reason
_LITERAL = {}              # ... and the `systemd-run` a seat's scope runs, and with what
_PROCESSES = {}            # the last reading of the process table, when, and how many hold it
_PROCESSES_LOCK = threading.RLock()
_FINDING = contextvars.ContextVar("_FINDING", default=None)   # the name `find` lists seats for
_KEEP_OPENED_ERROR = contextvars.ContextVar("_KEEP_OPENED_ERROR", default=False)


def refuse_start(cfg, model, providers, prompting=True):
    """The account a new seat on `model` opens on (`opening_account`), refusing one that
    cannot open here in `create`'s order: no working seat login, then its harness not installed
    (`config.harness_present`) -- a seat
    on that one opens a pane saying only that the harness ended.  Asked by `create`, `ensure`
    and `create`'s previews once the name is free and the model is known, before anything is
    saved or started for the seat; a move asks `orch.move`."""
    account = opening_account(cfg, model, providers, prompting)
    harness = config.model(cfg, model)["harness"]
    if not config.harness_present(harness, versions.live()):
        raise config.Error(f"{model}: {harness} is not installed on this machine; "
                           f"./install.sh, run in a terminal, installs it")
    return account


def choose(cfg, providers, pick=secrets.choice):
    """(model, reason).  One of the models [defaults] marks for orchestration, each as likely
    as any other however many of its efforts are marked, and never another offered model.

    The owner, 14 Dec 2026: "all of the models picked, then randomly just from those one is
    randomly picked by the system"; 16 Dec 2026: "Only marked models".  Of several, one whose
    harness is not installed, or that `usage.model_spent` says is spent, is passed over while
    another is not.  Pace does not enter into it, and usage never refuses the seat either -- a
    spent one launches anyway with a WARN naming it alone; otherwise it keeps `model_spent`'s
    reason word for word (on credits included).  One whose harness is not installed is refused
    at `refuse_start`.
    """
    pool = list(role_choices.marked(cfg, cfg["defaults"], "orchestrator"))
    if len(pool) > 1:
        pool = [name for name in pool if config.harness_present(
            config.model(cfg, name)["harness"], versions.live())] or pool
        pool = [name for name in pool if not usage.model_spent(cfg, name, providers)[0]] or pool
    model = pick(pool or [cfg["defaults"]["orchestrator"]])
    spent, why = usage.model_spent(cfg, model, providers)
    return model, (f"WARN {model}: {why}; launching {model} anyway" if spent else why)


def drawn_effort(cfg, model, record=None):
    """What a new seat records to orchestrate on `model` at one of the efforts [defaults] marks it
    at: its `efforts`, over those `record` holds, or nothing where its entry's own was drawn or no
    mark names it."""
    effort = role_choices.draw(cfg, cfg["defaults"], "orchestrator", model)
    if effort is None or effort == config.model(cfg, model)["effort"]:
        return {}
    return {"efforts": config.orchestrating_at(cfg["models"], record or {}, model, effort)}


@contextmanager
def scratch(dry_run):
    """Where the adapters called inside write a seat's rulebook, and whatever they make beside it.

    For a dry run, a directory of its own that is gone once the command is printed: a preview
    changes no rules a seat was opened with, and leaves none for a seat it never opens.
    """
    if not dry_run:
        yield
        return
    with tempfile.TemporaryDirectory(prefix="ak-dry-run-") as tmp:
        os.environ[config.RULEBOOK_DIR_ENV] = tmp
        try:
            yield
        finally:
            del os.environ[config.RULEBOOK_DIR_ENV]


@contextmanager
def for_seat(name, **told):
    """Name the seat for adapters and supply its client's hook environment when given.

    In $AGENTKIT_SESSION, the name every part of agentkit says a seat by, because the rulebook
    an adapter writes at launch is that seat's -- and a launch is often made from another seat,
    whose name is the one this process inherited.
    """
    def put(values):
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    told[config.SESSION_ENV] = name or ""
    before = {key: os.environ.get(key) for key in told}
    put(told)
    try:
        yield
    finally:
        put(before)


def account_order(cfg, model, readings, first=None):
    """Rank the configured subscriptions by this seat's model, never another model's cap.

    `first` -- a seat's home; for a new seat the provider's `seat_account`, else the usual
    login -- first while it has room for this model, the rest by room: a seat lives where
    its owner follows it, and only spills over when that one runs low.  An account on
    credits (`usage.on_credits`) has room only after every one with a window left, and one
    running low (`usage.model_low`) only after every one that is not.
    For a new seat, a login leading on a failed refresh that left no window to trust for
    `model` (`usage.failed_without_window`) goes after every one with room whose reading is
    `usage.trusted_for` it: it leads on being home alone, which had put a home answering a
    429 with no meter before a spare with room.  A seat's own home keeps its lead: whether an
    open seat leaves it is the watcher's to judge.
    """
    provider = config.model(cfg, model)["provider"]

    def rank(account):
        providers = {provider: readings[account]}
        amount, unknown = usage.model_budget(cfg, model, providers)
        return (usage.model_exhausted(cfg, model, providers)[0],
                usage.on_credits(cfg, model, providers),
                bool(usage.model_low(cfg, model, providers)), unknown is not None, -amount)
    accounts = config.accounts(cfg, provider) or list(readings)
    ordered = sorted((a for a in accounts if a in readings), key=rank)
    opening = first is None
    if opening:
        first = (cfg["providers"].get(provider) or {}).get("seat_account", config.DEFAULT_ACCOUNT)
    if first in ordered and not any(rank(first)[:3]):
        ordered = [first, *(a for a in ordered if a != first)]
    now = time.time()
    if opening and ordered and usage.failed_without_window(cfg, model, readings[ordered[0]], now):
        ordered.sort(key=lambda a: any(rank(a)[:3])
                     or not usage.trusted_for(cfg, model, readings[a], now))
    return ordered


def command(cfg, name, conversation=None, fresh=False, account=None, rulebook=None, line=None,
            cwd=None):
    """The TUI command line for this model, straight from its harness's adapter.

    Every harness can hold the seat: the adapter owns the flags, exactly as it does for a
    headless run, and nothing here knows what a bypass flag is called -- nor what resuming a
    conversation is spelled like, which is why the id is handed over as one more argument.

    `fresh` says that id names a conversation the harness has not opened yet and has to open its
    next one under -- Claude Code's `--session-id <uuid>` -- which is what lets a seat's
    conversation be written down before the seat exists.  A TUI that cannot be told one answers
    CANNOT_PIN, and then the answer here is None: that seat gets no launcher-issued id.

    The seat's rulebook is written before the adapter is asked, in this process, and named to
    it in $AGENTKIT_RULEBOOK: the adapter takes that file, where running `tools/rulebook.py` for
    it started a second Python with all of agentkit to import on every launch.  `rulebook` is
    that file where the caller wrote it for more than one asking.  What the harness checks
    before a launch is checked here too (its plugin's `checked`), and the adapter told so.
    `line` is what the harness opens on as its first prompt, in $AGENTKIT_FIRST_PROMPT, where
    its manifest says it takes one (`takes_line`); none is passed on from this process.  The
    config's `remote_control` goes in $AGENTKIT_REMOTE_CONTROL, so a seat's every launch follows
    it.
    """
    entry = config.launch_model(cfg, name, "orchestrator")
    adapter = config.adapter(entry["harness"], versions.live())
    rulebook = rulebook or write_rulebook(os.environ.get(config.SESSION_ENV, ""))
    told = {**config.account_env(account), config.RULEBOOK_ENV: str(rulebook),
            config.FIRST_PROMPT_ENV: line if line and takes_line(entry["harness"]) else "",
            config.REMOTE_CONTROL_ENV: "on" if config.remote_control(cfg) else "off"}
    told.update(harness_plugin(entry["harness"]).checked(told[config.ACCOUNT_ENV]))
    # a terminal the menu holds is no stdin: a key typed on it while a seat is made or put back
    # is the seat's, its harness the next to read it
    proc = subprocess.run([str(adapter), "interactive", entry["model"],
                           config.role_effort(entry, "orchestrator"),
                           *([conversation] if conversation else []),
                           *(["new"] if conversation and fresh else [])],
                          capture_output=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL if terminal.taken() else None,
                          env={**os.environ, **told}, cwd=cwd)
    if fresh and proc.returncode == CANNOT_PIN:
        return None
    line = proc.stdout.strip()
    if proc.returncode != 0 or not line:
        raise config.Error(f"{adapter.name} interactive exited {proc.returncode} without a command "
                           f"for {name}: {proc.stderr.strip()[-300:]}")
    try:
        cmd = shlex.split(line)
    except ValueError as exc:
        raise config.Error(f"{adapter.name} interactive printed a command that will not parse "
                           f"({exc}): {line[:200]}")
    if not cmd:
        raise config.Error(f"{adapter.name} interactive printed no command for {name}")
    # ak's editor is the seat's own, so the owner's unsent text can be set aside for a line of
    # ak's (agentkit/aside_editor.py)
    cmd = ["env", *(f"{key}={value}" for key, value in config.account_env(account).items()),
           *aside_editor.launch_env(os.environ, versions.live()), *cmd]
    # a seat's only instructions are its rulebook: a file its harness reads on its own, and
    # cannot be told not to, is refused rather than read beside it -- looked for in the home
    # the seat's own line runs the harness from, an account's where the adapter keeps one
    found = [path for path in config.unswitched_files(entry["harness"], command_env(cmd))
             if path.exists()]
    if found:
        raise config.Error(f"{name}'s harness reads {found[0]} on its own and has no switch for "
                           f"it, so a seat on it would take instructions beside its rulebook: "
                           f"move it away, or open the seat on a model of another harness")
    return cmd


def takes_line(harness):
    """Does that harness open on a first prompt its adapter puts on the command line?  Then a
    relaunch's line goes in as that, and nothing is typed into a TUI still loading.  Both this
    checkout's manifest and the installed adapter's (`versions.live`) must agree: `command` runs
    the installed adapter, so neither skew can drop a line or send it twice."""
    live = versions.live()
    codes = (None,) if live == config.REPO else (None, live)
    return all(isinstance(block, dict) and block.get("first_prompt") is True
               for code in codes
               for block in (config.manifest(harness, code).get("launch"),))


def command_env(cmd):
    """This process's environment as a command line's leading `env` words leave it: each
    `NAME=value` set, each `-u NAME` unset, through every `env` the line starts with."""
    values, words = dict(os.environ), list(cmd)
    while words and words[0] == "env":
        words.pop(0)
        while words:
            if words[0] == "-u" and len(words) > 1:
                values.pop(words[1], None)
                del words[:2]
            elif re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
                key, value = words.pop(0).split("=", 1)
                values[key] = value
            elif words[0].startswith("-"):
                words.pop(0)
            else:
                break
    return values


def fresh_command(cfg, name, seat=None, account=None, line=None, cwd=None, new=None):
    """(command, conversation) for a seat opening a conversation of its own, `new` the record a
    new or moved one is saved as once it opens (`write_rulebook`).

    The id is generated here, before anything starts, and handed to the adapter as one its
    harness has not opened yet, so the seat owns it from the moment it is launched.  A TUI that
    cannot be told an id -- Codex's, OpenCode's, Muse's -- gets its command without one, and that
    seat has no pinned conversation id. Codex and Muse record their actual id through a launch
    hook and OpenCode through its seat plugin.
    """
    conversation = str(uuid.uuid4())
    with for_seat(seat):
        rulebook = write_rulebook(seat or "", new)
        cmd = command(cfg, name, conversation, fresh=True, account=account, rulebook=rulebook,
                      line=line, cwd=cwd)
        if cmd:
            return cmd, conversation
        return command(cfg, name, account=account, rulebook=rulebook, line=line, cwd=cwd), None


# --- tmux sessions ----------------------------------------------------------


def socket_name():
    """The tmux server agentkit's seats live on.  Its own, and never the user's default one."""
    return os.environ.get(SOCKET_ENV) or home_socket()


def home_socket():
    """The server this HOME names when no caller names one.

    `SOCKET` belongs to the account's own home; any other HOME gets a server of that home's own,
    as config.py promises of ~/.agentkit.  An `ak` opened under a scratch HOME to try a screen
    once reached the seats' server, found no record of the seat whose side session it listed,
    took that for a forgotten seat (`forgotten`) and closed the session (`sweep_finished`).
    """
    try:
        account = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    except KeyError:    # a uid with no passwd entry, as in a container, has no home of its own
        account = None
    if Path.home().resolve() == account:
        return SOCKET
    return f"{SOCKET}-{hashlib.sha256(os.fsencode(config.HOME.resolve())).hexdigest()[:8]}"


def jobs_socket():
    """The server the toolkit's background work runs on: updates, never a seat.

    A sibling of the seats' server, so nothing the menu lists is a job and nothing a job does
    can be taken for a seat.
    """
    return socket_name() + JOBS


# --- the slice every agent process is started inside -------------------------
# The toolkit's processes are the machine's heaviest, and they were the ones with no ceiling
# of their own: a limit could only be put on the whole user unit, where the owner's own shells
# and editors sit under it too.  tmux 3.4 and newer put every pane in a scope under the slice
# its server was started in, so starting the server inside a slice of agentkit's own puts every
# pane, harness and run under one ceiling -- and leaves everything the owner starts by hand
# outside it.  The slice is transient: no unit file, no root, and nothing left behind when the
# last process in it exits.  `install.sh` writes the ceiling as a drop-in in the user's own
# unit directory.


def slice_name(socket=None):
    """The parent slice a server's processes live in: `agentkit.slice`, or a test child.

    systemd reads the dashes in a slice name as a path, so `agentkit-jobs.slice` is inside
    `agentkit.slice` and under the same ceiling -- and a test server's `agentkit-test.slice`
    is a corner of it that nothing the owner is running shares.
    """
    socket = socket_name() if socket is None else socket
    return SLICE if socket in ("", SOCKET) else f"{socket}.slice"


def seat_slice_name(socket=None):
    """The child slice for an interactive session on this server."""
    socket = socket_name() if socket is None else socket
    return SEATS_SLICE if socket in ("", SOCKET) else f"{socket}.slice"


def run_slice_name(socket=None):
    """The child slice for a detached run on this server."""
    socket = socket_name() if socket is None else socket
    return RUNS_SLICE if socket in ("", SOCKET) else f"{socket}-runs.slice"


def bus_env(env=None):
    """`env` with the user manager's bus in it, for a caller that inherited none.

    A tick from cron has no session at all, so `systemd-run --user` from one cannot find the
    manager that a login shell's environment points straight at.  The runtime directory is the
    uid's own, and the bus is the socket inside it; whatever the caller already carries is
    left alone, because a session that has its own is the authority on where its manager is.
    """
    env = dict(os.environ if env is None else env)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={env['XDG_RUNTIME_DIR']}/bus")
    return env


def user_manager():
    """Is there a user systemd manager here?

    A connection to the manager's own control socket in this PID namespace is the answer.
    Only a running `systemd --user` listens on one in the uid's runtime directory,
    so this says what neither
    a session bus address nor a file that is merely there can: a D-Bus socket may be
    anybody's, an address may name no path at all, and a socket left behind by a manager that
    has gone refuses the connection.  Connecting rather than asking `systemctl` is deliberate:
    this is on the way into every launch the toolkit makes, and a launch may not depend on
    starting a process of its own to find out whether it may start one.  A Mac, a container
    and a host without systemd all say no -- and every launch below then makes the plain start
    it always made.  Asked once per process: the answer cannot change under one command.
    """
    if "answer" not in _MANAGER:
        _MANAGER["answer"] = False
        if shutil.which("systemd-run"):
            control = Path(bus_env()["XDG_RUNTIME_DIR"], MANAGER_SOCKET)
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(5)
                    probe.connect(str(control))
                    # An outside manager cannot resolve a box's PIDs. Linux
                    # reports that socket peer's invisible PID as zero.
                    _MANAGER["answer"] = not hasattr(socket, "SO_PEERCRED") or struct.unpack(
                        "3i", probe.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                               struct.calcsize("3i")))[0] > 0
            except (OSError, ValueError):
                pass
    return _MANAGER["answer"]


def scope_oom_policy():
    """Does a scope here take `OOMPolicy=continue`?  A user manager of systemd 253 or later.

    An older `systemd-run` refuses the whole scope over it, and the run would start plainly,
    outside the slice and its cap; there a scope keeps the default, which stops it whole.  The
    version is the running manager's own answer (`257.13-1~deb13u1` is 257): no file names it
    reliably, since a build tags its library as it likes.  Asked once per process, and only of
    a manager `user_manager` found.  No answer counts as older.
    """
    with _OOM_POLICY_LOCK:
        if "answer" not in _OOM_POLICY:
            version = 0
            if user_manager():
                try:
                    said = subprocess.run(
                        ["systemctl", "--user", "show", "-p", "Version", "--value"],
                        capture_output=True, text=True, stdin=subprocess.DEVNULL,
                        env=bus_env(), timeout=SLICE_WAIT).stdout
                except (OSError, subprocess.SubprocessError):
                    said = ""
                found = re.match(r"\s*(\d+)", said)
                version = int(found.group(1)) if found else 0
            _OOM_POLICY["answer"] = version >= 253
        return _OOM_POLICY["answer"]


def seat_scope_run():
    """The `systemd-run` a seat's pane runs, by its full path, and the switch it is handed.

    From systemd 258 a scope expands `${NAME}` and `$$` in the command it runs, the way a
    service does, and a harness's arguments are its own to the letter -- a path, a receipt, a
    JSON value.  `--expand-environment=no` came in 254 and is harmless before 258; an older
    `systemd-run` refuses it, and the scope with it.  So the binary asked its version is the
    one the pane runs: a tmux server keeps the PATH it was started with, and a bare name
    there may find another.  Its full path, too: the pane starts in the seat's own directory,
    where a path found through a relative PATH entry names another file or none.  Such a one
    is joined to this directory as found, never tidied: a `..` after a symlink leaves the
    place the link points to, not the link's own directory.  An absolute one needs no
    directory, which a long-lived caller's may no longer have.  Asked once per process.
    """
    if "argv" not in _LITERAL:
        found_at = shutil.which("systemd-run")
        if found_at and not os.path.isabs(found_at):
            found_at = os.path.join(os.getcwd(), found_at)
        found_at = found_at or "systemd-run"
        try:
            said = subprocess.run([found_at, "--version"], capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=SLICE_WAIT).stdout
        except (OSError, subprocess.SubprocessError):
            said = ""
        found = re.match(r"\s*systemd (\d+)", said)
        _LITERAL["argv"] = [found_at, *(["--expand-environment=no"]
                                        if found and int(found.group(1)) >= 254 else [])]
    return _LITERAL["argv"]


def can_scope():
    """Can this process have a child of its own placed in the slice?

    Only from inside the user manager's own subtree.  A scope moves a process that already
    exists, and the kernel lets an unprivileged manager move one only within what it was
    delegated: a tick from cron sits in the system's own cgroup and may not be moved out of
    it, however reachable the manager is.  Work detached from there goes in as a service
    instead, which the manager starts inside the slice to begin with.
    """
    return host.user_manager_holds()


def in_slice(argv, unit, socket=None, env=None, target_slice=None, properties=()):
    """(argv, env) for a command that starts a server inside the slice, or both unchanged.

    A scope where this process may be moved with its child: the command is this process's,
    its output and its exit status are what the caller reports, and the server it leaves
    behind keeps the scope, and the slice, for as long as it runs.

    Where a scope cannot be made -- a tick from cron sits in the system's own cgroup, which
    nothing unprivileged may move a process out of -- the manager starts the command itself,
    as a service, so that the tick's servers are in the slice like everybody else's.  That
    one is `Type=forking`, because what the command leaves behind is the server: the command
    exits, systemd keeps what it forked, and the unit lives as long as the server does.  Its
    exit status still says whether the server came up; what tmux said about it is the plain
    retry's to report.
    """
    target_slice = seat_slice_name(socket) if target_slice is None else target_slice
    if not user_manager():
        return argv, env
    if can_scope():
        scope_properties = []
        values = iter(properties)
        for value in values:
            if value == "-p":
                property_value = next(values, "")
                if property_value == "Nice=10":
                    continue
                scope_properties.extend((value, property_value))
            else:
                scope_properties.append(value)
        return (["systemd-run", "--user", f"--slice={target_slice}", "--scope",
                 "--quiet", f"--unit={unit}", *scope_properties,
                 *( ("--",) if scope_properties else ()), *argv], bus_env(env))
    return detached_in_slice(argv, unit, dict(os.environ if env is None else env),
                             socket=socket, forking=True, target_slice=target_slice,
                             properties=properties)


def detached_in_slice(argv, unit, env, output=None, socket=None, forking=False,
                      target_slice=None, properties=(), wait=False):
    """(argv, env) for work the manager starts itself inside the slice.

    A service rather than a scope, because a scope moves the caller's own process into the
    slice and nothing unprivileged may move a process out of the system's cgroup, which is
    where cron puts a tick.  The manager starts a service itself, inside the slice, so it
    starts with the manager's environment and the manager's stdio instead of this process's:
    both are handed over by name.  `--collect` leaves nothing behind if it fails.
    `wait` forwards stdio, keeps the client until the work ends and returns its exit status.

    A unit's command line is not a shell's: systemd reads a dollar there as the start of a
    variable and `$$` as one plain dollar, so every dollar in it is doubled and the command
    is handed exactly what it would have been handed by a scope.  Values handed over with
    `--setenv` are the unit's environment, not its command, and are left as they are.
    """
    target_slice = slice_name(socket) if target_slice is None else target_slice
    if not user_manager():
        return argv, env
    return (["systemd-run", "--user", f"--slice={target_slice}", "--quiet", "--collect",
             f"--unit={unit}",
             *(["--wait", "--pipe"] if wait else []),
             *([f"--property=StandardOutput=append:{output}"] if output else []),
             *(["--property=Type=forking"] if forking else []),
             *properties,
             *[f"--setenv={key}={value}" for key, value in sorted(env.items())],
             *( ("--",) if properties else ()),
             *[part.replace("$", "$$") for part in argv]],
            bus_env(env))


def _cpu_pressure_total():
    """Host cumulative `some` CPU stall microseconds, or None on error or bad data."""
    try:
        total = host._pressure_total(host.PROC / "pressure/cpu")
    except (OSError, ValueError, TypeError):
        return None
    if isinstance(total, bool) or not isinstance(total, int) or not 0 <= total < 2 ** 64:
        return None
    return total


def _stall_grace(wait, elapsed, start_total, end_total):
    """Extra wait earned by CPU stalls during the initial budget, capped at `wait`."""
    if (start_total is None or end_total is None or end_total <= start_total
            or not (math.isfinite(elapsed) and elapsed > 0)):
        return 0.0
    stalled = (end_total - start_total) / 1_000_000
    unstalled = 1.0 - stalled / elapsed
    if unstalled <= 0.5:
        return float(wait)
    return min(float(wait), wait / unstalled - wait)


def marked_pid(marker, wait=0, parent=None):
    """The pid the placed work wrote for itself before it became the work, or None.

    `wait` is how long the manager is given to start the work: the mark is the only word on
    whether it ever ran, and that answer is worth waiting for.  `parent`, where the caller
    holds the process that carries the work, ends the wait early: a scope the manager never
    made takes its client with it, and there is nothing left to wait for.  When a still-running
    parent hits a positive `wait` under host CPU stalls, the wait extends once from the
    original deadline by at most one extra `wait` interval.
    """
    start = time.monotonic()
    deadline = start + wait
    # Sample host CPU pressure at start and (only if needed) at the original deadline, never
    # on every poll, so normal launches pay no repeated reads.
    stalls_at_start = (_cpu_pressure_total()
                       if parent is not None and math.isfinite(wait) and wait > 0 else None)
    while True:
        # read before the mark, so a client that went between the two is not believed over
        # the mark it left behind
        gone = parent is not None and parent.poll() is not None
        try:
            written = marker.read_text().strip()
        except OSError:
            written = ""
        if written.isdigit():
            marker.unlink(missing_ok=True)
            return int(written)
        now = time.monotonic()
        if not gone and now >= deadline and stalls_at_start is not None:
            deadline += _stall_grace(wait, now - start, stalls_at_start, _cpu_pressure_total())
            stalls_at_start = None
        if gone or now >= deadline:
            marker.unlink(missing_ok=True)
            return None
        time.sleep(0.02)


def stop_placed(unit, scoped, proc):
    """End a placement that is still on its way; True when nothing of it can come up.

    Left alone it would come up beside the plain start that follows, and the task would run
    twice.  A scope is this process's own to end: everything that launch made is in a process
    group of its own -- the client, and whatever it forks or becomes -- so the group is the
    whole of it.  A service is the manager's, so the manager is asked, and only its word
    counts: stopped, or a unit it does not have.  Anything else -- a refusal, a `systemctl`
    that will not run, one that does not answer in time -- leaves the placement in doubt, and
    a launch in doubt is never started a second time.
    """
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, TypeError):
        pass                    # already gone, or never a group of its own
    if scoped:
        return True
    try:
        stop = subprocess.run(["systemctl", "--user", "stop", f"{unit}.service"],
                              capture_output=True, encoding="utf-8", errors="replace",
                              env=bus_env(), timeout=SLICE_WAIT)
    except (OSError, subprocess.SubprocessError):
        return False
    return stop.returncode in (0, NO_SUCH_UNIT)


def unit_loaded(unit, uncertain=True):
    """Is a unit of that name still one the manager has?  Anything under it may yet run.

    Asked where an earlier attempt was left unresolved: a transient unit that has ended is
    collected and forgotten, so `not-found` is how the manager says that work is over.  An
    answer that does not come counts as a unit that is there, because the whole reason for
    asking is to not start a second copy of something that may still be running. Naming a
    new attempt passes `uncertain=None` so an unanswered probe does not become a long search.
    """
    try:
        shown = subprocess.run(["systemctl", "--user", "show", unit, "-p", "LoadState",
                                "--value"], capture_output=True, encoding="utf-8",
                               errors="replace", env=bus_env(), timeout=SLICE_WAIT)
    except (OSError, subprocess.SubprocessError):
        return uncertain
    return uncertain if shown.returncode != 0 else shown.stdout.strip() != "not-found"


def next_scope_unit(unit):
    """Choose a free transient name when a previous attempt still owns the base name.

    `start_in_slice` places work as a scope or, for a caller outside the user manager, a
    service, so a name is free only while neither is loaded.
    """
    if not user_manager():
        return unit
    for suffix in range(1, 100):
        candidate = unit if suffix == 1 else f"{unit}-{suffix}"
        for kind in ("scope", "service"):
            state = unit_loaded(f"{candidate}.{kind}", uncertain=None)
            if state is None:
                # Let the wrapper attempt the original name and make its usual plain fallback
                # if the bus is still unavailable.
                return unit
            if state:
                break
        else:
            return candidate
    raise OSError(f"no free systemd scope name for {unit}")


def start_in_slice(argv, unit, env, output, log=lambda _: None, target_slice=None,
                   properties=(), nice=False, placement=None, ends=True, stdin=subprocess.DEVNULL):
    """Start detached work inside the slice, appending its output to `output`; its pid.  The work
    inherits `stdin`, which a service the manager starts could not: where no scope can be made,
    work given one starts plainly."""
    return _start_in_slice(argv, unit, env, output, log, target_slice,
                           properties, nice, placement, ends, stdin=stdin)[0]


def _start_in_slice(argv, unit, env, output, log, target_slice, properties=(), nice=False,
                    placement=None, ends=True, *, stdout=None, wait=False, cwd=None,
                    stdin=subprocess.DEVNULL):
    """The placement shared by detached and foreground work; (pid, client, placed unit).

    A scope where this process may be moved with its child; a service, which the manager
    starts inside the slice itself, where it may not -- cron's cgroup is the system's, and
    nothing unprivileged is moved out of that one, so work detached from a tick would
    otherwise be the one thing running outside the ceiling.

    Only a cgroup counts a run's CPU and memory with its killed and orphaned processes, and
    only a process put in its scope at start stays there: moving it later races.  Process
    groups, tree walks and subreapers each lost a race in review, and a PID namespace's
    number names another namespace the moment it ends: a process is reached through a pidfd
    or a process ak holds, never by such a number.

    The work says for itself whether it started, and nothing else is read as evidence.  A
    mark means it ran, however briefly; no mark means nothing ran at all -- a scope the
    manager would not make, a unit it took and never forked, a `systemd-run` that could not
    be started -- and only then is the work started the plain way it always was.  Neither
    timing nor an exit status can tell those apart, because a task that finishes at once and
    a task that never began look the same in both, and guessing there is what would run a
    task twice.  Raises OSError where the plain start fails, and where a placement can be
    neither confirmed nor ended -- there the work may still come up, and a second start of
    it is worse than none: the caller says so, and the next try is a clean one.

    An attempt leaves a claim behind until it is resolved, and the next start of the same
    work reads it before anything else: while the manager still has that unit -- or cannot
    be asked about it at all -- nothing new is started, whatever the unit is doing.
    Otherwise the attempt that could not be ended and the attempt after it would be two of
    the same task, one of them started by a manager that was only slow or briefly away.

    A scope ends with the work, by `scope_ends` beside it, and stops what the work left
    running in it; a service already does.  `ends=False` keeps it past the work's death for
    a run's reaper, which reads there whether the memory cap ended it, then stops it.
    """
    target_slice = seat_slice_name() if target_slice is None else target_slice
    env = owner.unmarked(env)     # a unit outlives the command that starts it

    def set_scope(value, reason=None):
        if placement is not None:
            placement["scope"] = value
            if reason:
                placement["scope_reason"] = reason

    def spawn(command, environment, lower_nice=False):
        with ExitStack() as stack:
            out = stdout if stdout is not None else stack.enter_context(open(output, "a"))
            kwargs = {"stdout": out, "stderr": subprocess.STDOUT,
                      "stdin": stdin, "start_new_session": True,
                      "env": environment}
            if cwd is not None:
                kwargs["cwd"] = cwd
            if lower_nice:
                kwargs["preexec_fn"] = lambda: os.nice(10)
            return subprocess.Popen(command, **kwargs)

    # The claim an earlier attempt left is read first of all, before this host is even asked
    # whether it has a manager: a unit that may still come up is the reason not to start the
    # work, and a bus that cannot be asked about it is no reason to believe it is gone -- a
    # plain start then would be the second of that work, outside the slice as well.
    claim, marker = config.TMP / f"{unit}.placed", config.TMP / f"{unit}.launched"
    try:
        held = claim.read_text().strip()
    except OSError:
        held = ""
    if held and unit_loaded(held):
        raise OSError(f"{held} from an earlier start is still in {slice_name()}; the work is "
                      f"not started again beside it (its claim is {claim})")
    claim.unlink(missing_ok=True)

    if not user_manager():
        reason = "no user systemd manager"
        set_scope("none", reason)
        proc = spawn(argv, env, lower_nice=nice)
        return proc.pid, proc, None
    config.TMP.mkdir(parents=True, exist_ok=True)
    marker.unlink(missing_ok=True)
    scoped = can_scope()
    if not scoped and stdin != subprocess.DEVNULL:
        set_scope("none", "a service would not inherit its stdin")
        proc = spawn(argv, env, lower_nice=nice)
        return proc.pid, proc, None
    # A scope has no ExecContext, so Nice=10 is rejected as a unit property.  Lower the
    # actual work command inside the scope; the service fallback keeps Nice as its property.
    witness = ["sh", "-c", f"{scope_ends(unit)} {WITNESS}" if ends and scoped else WITNESS,
               str(marker),
               *( (["nice", "-n", "10"] if nice and scoped else []) ), *argv]
    service_properties = (*properties, *( ("-p", "Nice=10") if nice else () ),
                          *( ("-p", f"WorkingDirectory={cwd}") if cwd is not None else () ))
    placed, placed_env = (in_slice(witness, unit, env=env, target_slice=target_slice,
                                   properties=properties) if scoped
                          else detached_in_slice(witness, unit, env, None if wait else output,
                                                 target_slice=target_slice,
                                                 properties=service_properties, wait=wait))
    # written before the launch, so that a start this process does not live to finish is
    # still an attempt the next one knows to ask the manager about
    claim.write_text(f"{unit}.{'scope' if scoped else 'service'}")
    note = "nothing started in it"
    try:
        proc = spawn(placed, placed_env)
    except OSError as exc:
        proc, note = None, str(exc)
    if proc is not None:
        if scoped or wait:
            # the client waits on the manager before the work can exist, so a client that is
            # merely still there says nothing yet: only the mark says the work is running,
            # and a client gone without one says it never will
            pid = marked_pid(marker, wait=SLICE_WAIT, parent=proc)
            waiting = pid is None and proc.poll() is None
        else:
            # the client is gone as soon as the manager has the unit, so its own status says
            # whether there is anything to wait for, and the mark says whether it was forked
            try:
                status = proc.wait(timeout=SLICE_WAIT)
                refused = status != 0
                if refused:
                    note = f"systemd-run exited {status}"
            except subprocess.TimeoutExpired:
                refused = False
            pid = None if refused else marked_pid(marker, wait=SLICE_WAIT)
            waiting = pid is None and not refused
        if pid:
            claim.unlink(missing_ok=True)      # placed and running: the unit is the work's
            set_scope(unit)
            return pid, proc, f"{unit}.{'scope' if scoped else 'service'}"
        if waiting and not stop_placed(unit, scoped, proc):
            # it never said it was running, it was never refused, and it could not be ended
            # either: the manager may yet bring it up, and the plain start below would be
            # the second of it.  Nothing is started here at all, and the claim stays for
            # whoever tries next.
            raise OSError(f"{unit} is neither running in {slice_name()} nor stopped")
    claim.unlink(missing_ok=True)              # nothing of it is left to come up
    reason = f"systemd-run failed ({note})"
    set_scope("none", reason)
    log(f"WARN {unit} did not go into {target_slice} ({note}); started plainly")
    proc = spawn(argv, env, lower_nice=nice)
    return proc.pid, proc, None


def call_in_slice(argv, unit, env, output, timeout=None, log=lambda _: None,
                  target_slice=None, cwd=None):
    """Run foreground work with the shared placement and plain fallback; its exit status.

    `output` is the caller's open log: the client shares its descriptor, so a service's
    output advances the same offset the caller writes at. Cleanup ends a client still ours
    and asks the manager to stop placed work, on a timeout or interruption too.
    """
    _, proc, placed = _start_in_slice(
        argv, unit, env, None, log, target_slice, stdout=output, wait=True,
        cwd=Path.cwd() if cwd is None else cwd)
    try:
        return proc.wait(timeout=timeout)
    finally:
        try:
            if proc.returncode is None and proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
        finally:
            if placed:
                stop_scope(placed, log=log)


def scope_self(unit, target_slice, properties=(), placement=None):
    """Move this very process into a new scope `unit` in `target_slice`; True once it is there.

    The scope `in_slice` makes around a child, made around a process that already runs: the
    user manager is handed this pid, so nothing is started or exec'd and the process keeps its
    terminal, its signals and its pid.  `properties` are the `systemd-run -p` ones, which the
    manager takes typed here: a size in mebibytes as bytes, a number as one, the rest as words.
    Only this process's own cgroup is believed, once it names the scope.  Where no scope can be
    made the process stays where it is, and `placement` says why.
    """
    def unplaced(reason):
        if placement is not None:
            placement.update(scope="none", scope_reason=reason)
        return False

    if not user_manager():
        return unplaced("no user systemd manager")
    if not can_scope():
        # the kernel lets the manager move only what it was delegated (see `can_scope`)
        return unplaced("started outside the user manager, which cannot move it")
    typed = []
    for assignment in properties:
        if assignment == "-p":
            continue
        name, _, value = assignment.partition("=")
        if value.endswith("M") and value[:-1].isdigit():
            typed += [name, "t", str(int(value[:-1]) * 1024 * 1024)]
        else:
            typed += [name, "t" if value.isdigit() else "s", value]
    try:
        asked = subprocess.run(
            ["busctl", "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
             "org.freedesktop.systemd1.Manager", "StartTransientUnit", "ssa(sv)a(sa(sv))",
             f"{unit}.scope", "fail", str(2 + len(typed) // 3), "PIDs", "au", "1",
             str(os.getpid()), "Slice", "s", target_slice, *typed, "0"],
            capture_output=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
            env=bus_env(), timeout=SLICE_WAIT)
        failed = (f"busctl failed ({asked.stderr.strip() or f'exit {asked.returncode}'})"
                  if asked.returncode != 0 else None)
    except (OSError, subprocess.SubprocessError) as exc:
        failed = f"busctl failed ({exc})"
    # The cgroup is the answer whatever the client says: the manager queues the move as a job,
    # so one it took before the reply was lost or late may still land, and is waited for.
    deadline = time.monotonic() + SLICE_WAIT
    while not host.cgroup_contains(f"/{unit}.scope"):
        if time.monotonic() >= deadline:
            return unplaced(failed or f"{unit}.scope never took this process")
        time.sleep(0.02)
    if placement is not None:
        placement["scope"] = unit
    return True


def stop_scope(scope, log=lambda _: None, wait=True):
    """Ask systemd to stop a detached run's unit, including escaped grandchildren.

    A placement records the bare unit name, and `start_in_slice` makes it a scope or, for a
    caller outside the user manager, a service: a bare name stops whichever of the two it is.
    Waited for, True only when the manager stopped one of them and refused neither, so a
    caller falls back to ending the processes itself; unwaited, True when systemctl exits 0.
    """
    if not isinstance(scope, str) or not scope or scope == "none" or scope.startswith("none ("):
        return False
    if not user_manager():
        return False
    units = ([scope] if scope.endswith((".scope", ".service"))
             else [f"{scope}.scope", f"{scope}.service"])
    command = ["systemctl", "--user", "stop"]
    try:
        if not wait:
            if (threading.current_thread() is threading.main_thread()
                    and any(host.cgroup_contains(f"/{unit}") for unit in units)):
                # This process is in what it stops and on its way out: the stop is for what it
                # leaves behind, and the exit status a foreground caller reads stays its own.
                # A Python handler resets on exec, so new work still receives SIGTERM.
                signal.signal(signal.SIGTERM, lambda *_: None)
                # Python clears callable handlers during shutdown; a delayed stop must
                # still leave this process's exit status intact through that teardown.
                atexit.register(signal.signal, signal.SIGTERM, signal.SIG_IGN)
            # Waited on until queued (`--no-block`), not until done: the stop waits on this process.
            return subprocess.run([*command, *units, "--no-block"], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=SLICE_WAIT, start_new_session=True,
                                  env=bus_env(owner.unmarked())).returncode == 0
        # one unit at a time: for several, systemctl answers with the first one's error, and
        # the scope's "not loaded" would hide the service's refusal to stop
        codes = [subprocess.run([*command, unit], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=bus_env(), timeout=SLICE_WAIT).returncode
                 for unit in units]
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"WARN could not stop {scope}: {exc}")
        return False
    refused = [code for code in codes if code not in (0, NO_SUCH_UNIT)]
    if refused:
        log(f"WARN could not stop {scope}: systemctl exited {refused[0]}")
    return not refused and 0 in codes


def manager_cgroup():
    """The directory under the cgroup filesystem of all the user's systemd manager runs.

    Read, because asking `systemctl` would put a command between every screen and one line it
    prints: `user@<uid>.service`, which this process's own cgroup line names when it is in there
    too and the usual layout names when it is not.
    """
    service = f"user@{os.getuid()}.service"
    try:
        parts = [part for part in (host.process_cgroup() or "").split("/") if part]
        return host.cgroup_path().joinpath(*parts[:parts.index(service) + 1])
    except ValueError:
        return host.cgroup_path() / "user.slice" / f"user-{os.getuid()}.slice" / service


def slice_cgroup():
    """The slice's own directory there, which the manager makes with the slice's first process.
    systemd reads the dashes in a slice name as the path below it, so `agentkit-jobs.slice` is a
    directory inside `agentkit.slice`."""
    pieces = slice_name().removesuffix(".slice").split("-")
    return manager_cgroup().joinpath(*[f"{'-'.join(pieces[:depth + 1])}.slice"
                                       for depth in range(len(pieces))])


def run_slice_cgroup():
    """CPU readings for runs and their lander exclude seats in the sibling slice."""
    return slice_cgroup() / run_slice_name()


def slice_ceiling(name=None):
    """The task ceiling the drop-ins set for a slice, ak's unless named, or None where nothing
    sets one.

    The live task ceiling appears with the slice's first process, and is real before
    that: it is in the drop-in `install.sh` wrote, or in the one `systemctl --user
    set-property` persists beside it.  The last file to name it wins, which is how systemd
    reads them too.
    """
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    found = None
    for base in ("systemd/user", "systemd/user.control"):
        for path in sorted((config_home / base / f"{name or slice_name()}.d").glob("*.conf")):
            try:
                lines = path.read_text().splitlines()
            except OSError:
                continue
            for line in lines:
                key, _, value = line.partition("=")
                if key.strip() == "TasksMax" and value.strip().isdigit():
                    found = int(value.strip())
    return found


def memory_spec_mb(text, mem_total_mb=None):
    """One systemd memory value in mebibytes, or None for `max` / `infinity`.

    A bare number is bytes, the way the cgroup file writes it.  `K`, `M`, `G` and
    `T` are the 1024-based suffixes systemd uses.  A percentage is a share of
    `mem_total_mb`, and is None until that total is known: guessing a share of an
    unknown machine is how a cap ends up larger than the slice above it.
    """
    text = text.strip()
    if text.lower() in ("", "max", "infinity"):
        return None
    match = re.fullmatch(r"(\d+)([KMGT%]?)", text, re.IGNORECASE)
    if not match:
        return None
    number = int(match.group(1))
    suffix = match.group(2).upper()
    if suffix == "%":
        if not mem_total_mb:
            return None
        return mem_total_mb * number // 100
    scale = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}
    return number * scale[suffix] // (1024 * 1024)


def slice_memory_max_mb(mem_total_mb=None, meminfo=None):
    """The slice's MemoryMax in mebibytes, or None when it sets none.

    This is the ceiling a run's own cap is a fraction of.  It is read from the
    drop-in rather than from the live cgroup, because the ceiling is real before
    the slice's first process and the file is what survives a reboot.  The last
    file to name it wins, as it does for the task ceiling.  A percentage needs
    MemTotal; pass it, or it is read once from `meminfo`.  `max` and `infinity`
    are no ceiling.
    """
    total = mem_total_mb
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    found = None
    for base in ("systemd/user", "systemd/user.control"):
        for path in sorted((config_home / base / f"{slice_name()}.d").glob("*.conf")):
            try:
                lines = path.read_text().splitlines()
            except OSError:
                continue
            for line in lines:
                key, _, value = line.partition("=")
                if key.strip() != "MemoryMax":
                    continue
                text = value.strip()
                if text.lower() in ("max", "infinity"):
                    found = None
                    continue
                if text.endswith("%") and total is None:
                    total = host._mem_total_mb(meminfo)
                parsed = memory_spec_mb(text, total)
                if parsed is not None:
                    found = parsed
    return found


def slice_tasks():
    """(tasks running, the ceiling) as the slice says; None for either nothing says.

    A slice with nothing in it has no directory at all -- so it holds no tasks, and its
    ceiling is whatever its drop-ins ask for -- and one nobody gave a ceiling says `max`,
    which is not a number and is not reported as one.
    """
    current, ceiling = host.cgroup_tasks(slice_cgroup())
    return (0 if current is None and ceiling is None else current,
            ceiling if ceiling is not None else slice_ceiling())


def slice_line():
    """The one line the screens say about where the agents run.  Asked once per process.

    `no slice` is not a warning.  A host with no user systemd manager starts its seats plainly,
    the way the toolkit always did, and this says which of the two happened here.
    """
    if "line" not in _SLICE:
        if not user_manager():
            _SLICE["line"] = NO_SLICE
        else:
            tasks, ceiling = slice_tasks()
            room = (f"{round(100 * tasks / ceiling)}% of its ceiling"
                    if tasks is not None and ceiling else "no ceiling set")
            count = tasks or 0
            _SLICE["line"] = (f"slice {slice_name()} · {count} "
                              f"task{'' if count == 1 else 's'} · {room}")
    return _SLICE["line"]


def tmux_argv(socket, *args):
    """One tmux command line, on the real tmux (`guard.real`) and never a seat's guard: ak's own
    calls are not a seat's.  `socket=""` is the default server, where the legacy seats are."""
    return [guard.real("tmux"), *(["-L", socket] if socket else []), *args]


def tmux_env(client=False):
    """The environment a tmux command runs with: unmarked, $TMUX dropped unless a client is wanted.

    Inside somebody else's tmux, $TMUX is what a bare tmux command would follow -- so it goes,
    and the server named on the command line is the only one that can be reached.  Only
    `switch-client` keeps it, because without it there is no client to switch.  The mark goes
    from every one (`owner`), and so does the version a run is pinned to (`versions.unpinned`),
    and what says a main screen is behind a client (MENU_ENV, which `attach` sets): any may start
    a server, whose global environment is the starting client's; a pane takes the PATH of the
    client that spawns it, and both outlive the caller.
    """
    return {k: v for k, v in versions.unpinned(owner.unmarked()).items()
            if k != MENU_ENV and (client or k != "TMUX")}


def tmux_out(*args, socket=None, client=False, unit=None, timeout=None, path_shim=False,
             rows=False, utf8=False, input=None, errors="replace"):
    """(exit code, output) of one tmux command; 127 when there is no tmux to ask.  The output is
    stripped, unless `rows` keeps a capture's leading blank rows, where each row's place counts.
    `utf8` asks as a UTF-8 client, for what must come back as it is: tmux shows a client outside
    a UTF-8 locale every other letter as `_`.  `input` is what the command reads on stdin, and
    `errors` how a byte of the output that is no UTF-8 is read.

    `unit` names the transient scope a command that starts a server runs in, so that the
    server -- and every pane it ever opens -- lives in agentkit's slice.  Where the scope
    cannot be made, the command is run again plainly: a seat outside the ceiling is worth
    more than no seat at all, and the same is true of a job.

    Targets are `={name}:`, as a bare name also matches any longer one; and a test's fake tmux
    answers only what real tmux 3.5a does.  A call that is not answered within its `timeout`
    (`TMUX_CEILING` unless the caller says) ends as a refusal, 124: a wedged pane holds every
    client of its server, and the tick that asked goes on without that answer.
    """
    fix_term()
    socket = socket_name() if socket is None else socket
    argv, env = tmux_argv(socket, *(("-u",) if utf8 else ()), *args), tmux_env(client)
    plain = argv
    if path_shim:
        # tmux gives a pane it spawns the PATH of the client that asked, over the session env, so
        # the seat guard's dir is put first on this client's PATH: the harness's `tmux` is the shim.
        env = {**env, "PATH": os.pathsep.join([str(guard.install_shim()), env.get("PATH", "")])}
    if unit:
        argv, env = in_slice(argv, unit, socket, env)
    timeout = TMUX_CEILING if timeout is None else timeout
    try:
        proc = subprocess.run(argv, capture_output=True, encoding="utf-8", errors=errors,
                              env=env, timeout=timeout, input=input)
    except OSError as exc:
        return 127, str(exc)
    except subprocess.TimeoutExpired:
        # the command's name, never its words: send-keys carries what the owner typed
        return 124, f"tmux did not answer {next(iter(args), '')} within {timeout:g} s"
    if proc.returncode != 0 and argv != plain:
        return tmux_out(*args, socket=socket, client=client, timeout=timeout, path_shim=path_shim,
                        rows=rows, utf8=utf8, input=input, errors=errors)
    out = proc.stdout + proc.stderr
    return proc.returncode, out.rstrip() if rows else out.strip()


def tmux_size(lists):
    """What those command lists take of one tmux call's message, in bytes."""
    return sum(len(word.encode()) + 1 for words in lists for word in (";", *words))


def tmux_set(target, option, text, more=False):
    """The command that sets that option to that text, or with `more` adds the text to it."""
    return ["set-option", *(["-a"] if more else []), "-t", target, option, tmux_literal(text)]


def tmux_option(target, option, text, socket=None):
    """Set that option to that text: in one call, and where tmux refuses that and the text is
    longer than a call carries, in pieces, each after the first added to it (`set-option -a`).
    The answer is the last call's: (0, "") once the option holds the text.  Between its pieces
    the option holds the start of the text, so whoever else writes that option is kept out
    until this returns (the bar's lock, `statusbar._tell`)."""
    answer = tmux_out(*tmux_set(target, option, text), socket=socket)
    if answer[0] == 0:
        return answer
    # what a call has left for a piece beside its other words and the escape `tmux_literal` adds
    room = TMUX_MESSAGE - tmux_size([tmux_set(target, option, "\\", more=True)])
    pieces, size = [""], 0
    for char in text:   # cut between characters, never inside one
        wide = len(char.encode())
        if size + wide > room:
            pieces.append("")
            size = 0
        pieces[-1] += char
        size += wide
    for at, piece in enumerate(pieces if len(pieces) > 1 else ()):
        answer = tmux_out(*tmux_set(target, option, piece, more=at > 0), socket=socket)
        if answer[0] != 0:
            break
    return answer


def tmux_options(told, then=(), socket=None):
    """Set options on tmux, then run the command lists `then`, in as few calls as its message
    takes (`tmux_lists`).  `told` is what to set in the order it is said, each (first,
    options) of (target, option, text): the options are one command list, which tmux runs
    whole.  A list longer than a message is asked by itself where it stands, and where tmux
    refuses it `first` and then its options are told alone, to the first tmux refuses, a long
    text in pieces (`tmux_option`): what tmux would refuse only for its length is set all the
    same.  The answer is `tmux_lists`' for what went with `then`."""
    fitting = []
    for first, options in told:
        words = [word for option in options for word in (";", *tmux_set(*option))][1:]
        if tmux_size([words]) <= TMUX_MESSAGE:
            fitting.append(words)
            continue
        tmux_lists(fitting, socket=socket)
        fitting = []
        if tmux_out(*words, socket=socket)[0] != 0:
            for option in (*first, *options):
                if tmux_option(*option, socket=socket)[0] != 0:
                    break
    return tmux_lists([*fitting, *then], socket=socket)


def tmux_lists(lists, socket=None):
    """Run those command lists in as few tmux calls as its message takes: one, unless they are
    long.  tmux stops a call at the first command that fails, so the lists sent with one that
    did are then run one by one: each sets what it can, as when each had a call of its own.  The
    answer is (0, "") when every list ran, else the first failure's."""
    calls, failed = [], (0, "")
    for words in lists:
        if not calls or tmux_size((*calls[-1], words)) > TMUX_MESSAGE:
            calls.append([])
        calls[-1].append(words)
    for sent in calls:
        answers = [tmux_out(*[word for words in sent for word in (";", *words)][1:], socket=socket)]
        if answers[0][0] != 0 and len(sent) > 1:
            answers = [tmux_out(*words, socket=socket) for words in sent]
        failed = next((answer for answer in (failed, *answers) if answer[0] != 0), failed)
    return failed


def dead(socket):
    """The sessions on that server whose panes have all exited but which tmux still holds."""
    rc, out = tmux_out("list-panes", "-a", "-F", "#{session_name}\t#{pane_dead}", socket=socket)
    if rc != 0:
        return set()
    alive, gone = set(), set()
    for line in out.splitlines():
        name, _, flag = line.partition("\t")
        (gone if flag == "1" else alive).add(name)
    return gone - alive


def agent_programs():
    """{harness: the names a process in a pane goes by when it runs that harness}, for every
    adapter's.

    Each adapter names its harness's program as the first word of its `[update] version`
    command -- `grok` for Grok's -- and the adapter's own name stands for it besides;
    `[launch] programs` adds the names, as patterns, of what that command goes on to run --
    Muse's launcher execs `muse-bin-<build>`.  Read the way `config.seat_env_names` reads
    them: the adapter directory first, this checkout's own beside it.
    """
    override = os.environ.get(config.ADAPTER_DIR_ENV)
    roots = ([Path(override).expanduser(), config.REPO / "adapters"] if override
             else [config.REPO / "adapters"])
    found = {}
    for root in roots:
        try:
            paths = sorted(root.glob("*.toml"))
        except OSError:
            continue
        for path in paths:
            names = found.setdefault(path.stem, {path.stem})
            try:
                facts = config.manifest(path.stem)
            except config.Error:
                continue
            block = facts.get("update")
            version = block.get("version") if isinstance(block, dict) else None
            if isinstance(version, list) and version and isinstance(version[0], str):
                names.add(Path(version[0]).name)
            block = facts.get("launch")
            named = block.get("programs") if isinstance(block, dict) else None
            names.update(n for n in named or [] if isinstance(n, str))
    return found


def program(words, full=False):
    """What a process is running: its own program, or the script file an interpreter was handed.

    Only an interpreter's script operand is a program, read past its options by its own grammar
    -- `bash -e /opt/bin/claude` and `python3 -O /opt/bin/claude` run claude -- and nothing is
    one where the interpreter was handed no file: `bash -c 'claude || sleep 600'` outlives the
    claude it started, and is bash.  `ssh claude sleep 600` runs ssh, whatever its host is called.
    `full` preserves the operand's path so a client can distinguish npm's entry point.
    """
    name = Path(words[0]).name if words else ""
    grammar = next((g for g in INTERPRETERS if g[0].fullmatch(name)), None)
    if grammar is None:
        return words[0] if full and words else name
    _, starts, takes, long_takes, modes, long_modes = grammar
    rest = iter(words[1:])
    for word in rest:
        if word == "--":
            word = next(rest, "")
            return (word if full else Path(word).name) if word else name
        if word.startswith("--"):
            option = word.split("=", 1)[0]
            if option in long_modes:
                return name
            if option in long_takes and "=" not in word:
                next(rest, None)
            continue
        if word == "-":
            return name                   # the script is stdin
        if word[:1] in starts:
            for place, letter in enumerate(word[1:], 1):
                if letter in modes:
                    return name
                if letter in takes:
                    if place == len(word) - 1:
                        next(rest, None)  # its argument is the next word, not the script
                    break                 # ... or the rest of this one
            continue
        return word if full else Path(word).name
    return name


@contextmanager
def one_reading():
    """Everything inside shares one reading of the process table, however long it takes.

    The watch tick runs in one: its every `find` and every card asks what the panes are
    running, and one `ps` answers all of them.  Overlapping ticks share it until the last leaves.
    """
    with _PROCESSES_LOCK:
        held = _PROCESSES.get("held", 0)
        if not held:
            _PROCESSES.clear()
        _PROCESSES["held"] = held + 1
    try:
        yield
    finally:
        with _PROCESSES_LOCK:
            _PROCESSES["held"] -= 1
            if not _PROCESSES["held"]:
                _PROCESSES.clear()


class _ProcessTable(Mapping):
    """Keep long commands whole until a search visits their PID."""

    def __init__(self, output):
        self._rows = {}
        self._lock = threading.Lock()
        for line in output.splitlines():
            parts = line.split(None, 2)
            try:
                pid, parent = int(parts[0]), int(parts[1])
            except (IndexError, ValueError):
                continue
            self._rows[pid] = parent, parts[2] if len(parts) == 3 else ""
        self.children = _children(self._rows)

    def __getitem__(self, pid):
        row = self._rows[pid]
        if isinstance(row[1], list):
            return row
        with self._lock:
            parent, command = self._rows[pid]
            if isinstance(command, str):
                self._rows[pid] = parent, command.split()
            return self._rows[pid]

    def __contains__(self, pid):
        return pid in self._rows

    def __iter__(self):
        return iter(self._rows)

    def __len__(self):
        return len(self._rows)


def _children(table):
    if isinstance(table, _ProcessTable):
        return table.children
    children = {}
    for pid, (parent, _) in table.items():
        children.setdefault(parent, []).append(pid)
    return children


def processes():
    """{pid: (ppid, the words of its command)} from one `ps`, or None where there is none.

    Held for as long as `one_reading` lasts, else for AGENT_LOOK_EVERY seconds: a menu draw
    asks for every seat, and one table answers them all.  A failed reading is held too.  A
    screen's pass (`look`) holds it while reading it costs at most `open_runs.SHARE` of a core,
    `open_runs.CEILING` at most: hundreds of processes made each `ps` a fifth of a second here.
    """
    with _PROCESSES_LOCK:
        return _processes()


def _processes():
    every = AGENT_LOOK_EVERY
    if look.passing() and "took" in _PROCESSES:
        every = max(every, min(open_runs.CEILING, _PROCESSES["took"] / open_runs.SHARE))
    if "table" in _PROCESSES:
        # A nested lookup may invalidate the reading during the clock read.
        table, at = _PROCESSES["table"], _PROCESSES["at"]
        if _PROCESSES.get("held") or time.monotonic() - at < every:
            return table
    table, began = None, time.monotonic()
    try:
        proc = subprocess.run(["ps", "-A", "-ww", "-o", "pid=", "-o", "ppid=", "-o", "args="],
                              capture_output=True, encoding="utf-8", errors="replace")
    except OSError:
        proc = None
    if proc is not None and proc.returncode == 0:
        table = _ProcessTable(proc.stdout)
    _PROCESSES.update(at=time.monotonic(), table=table, took=time.monotonic() - began)
    return table


def _agentless(panes):
    """Of `{session: live pane pids}`, the ones with no interactive harness (`agent_in`)."""
    table = processes_of(_pane_pids(panes)) if panes else None
    if table is None:
        return set()
    return {name for name, pids in panes.items() if not agent_in(pids, table)}


def agentless(socket, names):
    """Of those sessions, the ones with no interactive harness under a live pane of theirs
    (`agent_in`).

    A pane the reading has not seen is newer than it, so the table is read again: a session
    just started is judged by what it runs, and a watcher is no seat for as long as a reading
    is kept.  A pane that reading has not seen either has ended, and runs nothing.
    What tmux or `ps` could not answer says nothing, and nothing is called agentless on it.
    """
    return _agentless(live_panes(socket, names))


def live_panes(socket, names):
    """{session: the pids of its live panes} of those sessions; None where tmux cannot say."""
    if not names:
        return {}
    rc, out = tmux_out("list-panes", "-a", "-F", "#{session_name}\t#{pane_pid}\t#{pane_dead}",
                       socket=socket)
    if rc != 0:
        return None
    panes = {name: [] for name in names}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0] in panes and parts[1].isdigit() and parts[2] != "1":
            panes[parts[0]].append(int(parts[1]))
    return panes


def _pane_pids(panes):
    return tuple(pid for pids in panes.values() for pid in pids)


def pane_harness(pid):
    """The harness running in the pane whose process that is (`agent_in`), or None where none
    does or `ps` cannot say: a seat whose model left the config runs one all the same."""
    table = processes_of([pid])
    return agent_in([pid], table) if table else None


def processes_of(pids):
    """`processes`, read again where its reading has not seen one of those: a pane started
    since it is judged by what it runs."""
    pids = tuple(pids)   # finish the caller's iteration outside the lock
    with _PROCESSES_LOCK:
        table = processes()
        return processes() if _invalidate(table, pids) else table


def _invalidate(table, pids):
    """Under the process lock, discard a reading missing a pane and say if it needs replacing.
    A lookup delayed in tmux can only discard the reading it started with."""
    if table is None or all(pid in table for pid in pids):
        return False
    if _PROCESSES.get("table") is table:
        _PROCESSES.pop("table")
    return True


def agent_program(words, programs=None):
    """The harness that a process started with those words runs, by the names its program goes by
    (`agent_programs`), each matched against as much of the program's path as it has, or None."""
    running = program(words, full=True).split("/")
    return next((harness for harness, names in (programs or agent_programs()).items()
                 if any(fnmatch.fnmatchcase("/".join(running[-name.count("/") - 1:]), name)
                        for name in names)), None)


def agent_in(pids, table):
    """The harness of the agent at or under those processes of that table (`processes`), by the
    names its program goes by (`agent_programs`), or None.  An ak worker and everything under
    it belong to a run, not an interactive seat."""
    children = _children(table)
    programs = agent_programs()
    stack, seen = [pid for pid in pids if pid in table], set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        if harness := agent_program(table[pid][1], programs):
            try:
                env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                if b"AK_RUN_ROLE=worker" in env:
                    continue         # its descendants cannot make a seat either
            except OSError:
                pass                 # an unreadable role is no proof this is a worker
            return harness
        stack.extend(children.get(pid, []))
    return None


def bind_pane(session):
    """Give an older Claude launch its pane once, from its own interactive command.

    The client is the pane's process or the immediate child of our seat wrapper.
    Searching deeper would let a shell's or another client's nested Claude claim it.
    """
    from .harness import claude
    if session.get("exited"):
        return
    name, server = session["name"], seat_socket(session)
    record = config.session_records().get(name, {})
    conversation = record.get("conversation")
    if seat_harness(record) != "claude" or not claude.resumable(record, None, conversation):
        return
    rc, saved = tmux_out("show-options", "-qv", "-t", f"={name}:", PANE_OPTION, socket=server)
    if rc or saved:
        return
    rc, out = tmux_out("list-panes", "-s", "-t", f"={name}:", "-F",
                       "#{pane_id}\t#{pane_pid}\t#{pane_dead}", socket=server)
    if rc or not out:
        return
    table, candidates = processes() or {}, []
    children = _children(table)
    for line in out.splitlines():
        parts = line.split("\t")
        if (len(parts) != 3 or not re.fullmatch(r"%[0-9]+", parts[0])
                or not parts[1].isdigit() or parts[2] != "0"):
            continue
        pane, root = parts[0], int(parts[1])
        root_words = table.get(root, (0, []))[1]
        clients = ((table[pid][1] for pid in children.get(root, ()))
                   if program(root_words) == "idle-compact.py" else [root_words])
        for words in clients:
            command = root_words + words
            if (claude.is_process(words) and "-p" not in command and "--print" not in command
                    and any((flag, conversation) in zip(argv, argv[1:])
                            for argv in (root_words, words) for flag in ("--session-id", "--resume"))):
                candidates.append(pane)
                break
    if len(candidates) == 1:
        tmux_out("set-option", "-t", f"={name}:", PANE_OPTION, candidates[0], socket=server)


def owns_hook(session, pid, is_client):
    """A hook must come from the client in the pane agentkit launched.

    Other panes inherit AGENTKIT_SESSION, so the launch's saved pane must match first.
    Nested clients inherit even TMUX_PANE; their ancestry names both clients.
    """
    here, pane = os.environ.get("TMUX", "").partition(",")[0], os.environ.get("TMUX_PANE", "")
    if session.get("exited") or not here or not pane:
        return False
    rc, out = tmux_out("display-message", "-p", "-t", pane,
                       f"#{{socket_path}}\t#{{session_name}}\t#{{pane_pid}}\t#{{{PANE_OPTION}}}",
                       socket=seat_socket(session))
    parts = out.split("\t")
    if (rc or len(parts) != 4 or parts[:2] != [here, session["name"]]
            or not parts[2].isdigit() or parts[3] != pane):
        return False
    root, table = int(parts[2]), processes() or {}
    seen, clients = set(), 0
    while pid in table and pid not in seen:
        seen.add(pid)
        parent, words = table[pid]
        if is_client(words):
            if "-p" in words or "--print" in words:
                return False
            clients += 1
        if pid == root:
            return clients == 1
        pid = parent
    return False


def tagged(socket, ids):
    """Of those sessions, by id, the ones a seat's tmux shim tagged as that seat's
    (`guard.tmux_owned`), asked in one call however many there are.

    Only the session's own environment counts: `#{}` falls back to the server's, which holds a
    tag whenever a process in a tagged pane started the server.  `source-file` reads the asks on
    stdin, which no call's size caps, and each line as a command list of its own, whose
    `show-environment` fails, before the session is named, where the session holds no tag of
    its own; an empty tag names no seat.
    """
    asks = "".join(f"show-environment -t '{sid}' {guard.TMUX_OWNER} ; display-message -p -t "
                   f"'{sid}' '{sid} #{{{guard.TMUX_OWNER}}}'\n"
                   for sid in ids if re.fullmatch(r"\$[0-9]+", sid))
    if not asks:
        return set()
    _, out = tmux_out("source-file", "-", socket=socket, input=asks)
    return {sid for sid, _, owner in (line.partition(" ") for line in out.splitlines())
            if sid in ids and owner}


def _session_tagged(socket, sid):
    """Whether that one session holds a non-empty owner tag; None if tmux cannot confirm it."""
    if not re.fullmatch(r"\$[0-9]+", sid):
        return None
    asks = (f"show-environment -t '{sid}' {guard.TMUX_OWNER} ; display-message -p -t '{sid}' "
            f"'{sid} tag #{{!=:#{{{guard.TMUX_OWNER}}},}}'\n"
            f"has-session -t '{sid}' ; display-message -p -t '{sid}' '{sid} present'\n")
    _, out = tmux_out("source-file", "-", socket=socket, input=asks, utf8=True,
                      errors="surrogateescape")
    lines = set(out.split("\n"))
    if f"{sid} tag 1" in lines:
        return True
    return False if f"{sid} present" in lines else None


def seated(socket, sessions, finding=None, panes=None):
    """Of one tmux server's sessions, each name with its id and mark, the names that are seats.

    A session agentkit did not start -- no mark and no record -- is a seat only while an agent
    runs in it, and never once a seat has tagged it (`tagged`): somebody's `tmux new` with a
    harness in it is one; a watcher loop an orchestrator left there is nobody's, and a session
    a seat started is that seat's, whatever runs in it, so neither is ever listed, carded or
    counted, on any screen or bar.  A new pane in any untagged session can refresh the reading
    that decides which server wins.  Where none can match `find`, leave that refresh to the
    next reader, even if the pane closes in the meantime.  `panes`, when already read for those
    sessions (`{name: live pids}`), avoids a second server-wide pane scan.
    """
    unmarked = {name: sid for name, (sid, mark) in sessions.items() if mark != "1"}
    if unmarked and finding is not None and not look.passing() and named(finding, unmarked) is None:
        # A pass keeps the first reading of the records. Outside it only a kept process
        # table can need any of these names to tell which new panes to check.
        with _PROCESSES_LOCK:
            if _PROCESSES.get("table") is None:
                return set(sessions).difference(unmarked)
    records = config.session_records() if unmarked else {}
    strangers = {name: sid for name, sid in unmarked.items() if name not in records}
    seats = set(sessions) - set(strangers)
    if strangers and finding is not None and named(finding, strangers) is None:
        # Only a kept process reading might need these sessions' untagged panes.
        with _PROCESSES_LOCK:
            if _PROCESSES.get("table") is None:
                return seats
    if panes is None:
        owned = tagged(socket, set(strangers.values()))
        untagged = {name for name, sid in strangers.items() if sid not in owned}
    else:
        untagged = {name for name, sid in strangers.items()
                    if _session_tagged(socket, sid) is False}
    if not untagged:
        return seats
    if finding is None or named(finding, untagged) is not None:
        if panes is None:
            return seats | (untagged - agentless(socket, untagged))
        return seats | (untagged - _agentless({name: panes.get(name, []) for name in untagged}))
    with _PROCESSES_LOCK:
        table = _PROCESSES.get("table")
    if table is not None:
        known = (live_panes(socket, untagged) if panes is None
                 else {name: panes.get(name, []) for name in untagged})
        pids = _pane_pids(known or {})
        with _PROCESSES_LOCK:
            _invalidate(table, pids)
    return seats


# A path is any bytes but NUL.  tmux prints them as they are, or some (3.5a) as `\r` and `\351`
# but a backslash, a tab and a newline as they are; and text output reads a CR as a newline.
# Those four escaped too, a path comes back in its row, byte for byte (`printed_path`).
SESSION_PATH, PANE_PATH = (f"#{{s/\\\\/\\\\\\\\/;s/\t/\\\\t/;s/\n/\\\\n/;s/\r/\\\\r/:{path}}}"
                           for path in ("session_path", "pane_current_path"))


def printed_path(text):
    """The path tmux printed so: back to its bytes as read (UTF-8), then as this process names one."""
    return os.fsdecode(text.encode(errors="surrogateescape").decode("unicode_escape")
                       .encode("latin-1"))


_SESSION_FIELDS = (f"#{{session_name}}\t{SESSION_PATH}\t#{{session_created}}\t"
                   f"#{{session_attached}}\t#{{{MARK}}}\t#{{session_id}}")


def _session_row(name, path, created, attached, legacy, sid):
    try:
        created = int(created)
    except ValueError:
        created = int(time.time())
    return {"name": name, "path": printed_path(path), "created": created,
            "attached": attached not in ("", "0"), "exited": False,
            "legacy": legacy, "resumable": False, "id": sid}


def server_sessions(socket, marked_only, legacy, finding=None):
    """The seats one tmux server is holding (`seated`): name, path, created, attached, exited."""
    # One flag per pane across all windows, while the name still belongs to this id.
    rc, out = tmux_out("list-sessions", "-F", _SESSION_FIELDS + " #{W:#{P:#{pane_dead}}}", socket=socket,
                       errors="surrogateescape")
    if rc != 0:
        return []
    found, listed, flags = [], {}, {}
    for line in out.split("\n"):
        parts = line.split("\t")
        if len(parts) != 6:
            continue
        name, path, created, attached, mark, sid = parts
        if marked_only and mark != "1":
            continue
        sid, _, panes = sid.partition(" ")
        if re.fullmatch("[01]+", panes):
            flags[name] = panes
        found.append(_session_row(name, path, created, attached, legacy, sid))
        listed[name] = (sid, mark)
    seats = seated(socket, listed, finding)
    found = [session for session in found if session["name"] in seats]
    if any(s["name"] not in flags for s in found):   # tmux didn't expand the pane loop
        exited = dead(socket)
    else:
        exited = {name for name, panes in flags.items() if "0" not in panes}
    for session in found:
        session["exited"] = session["name"] in exited
    return found


_HOME_PATH = "#{s/\\\\/\\\\\\\\/;s/\t/\\\\t/;s/\n/\\\\n/;s/\r/\\\\r/:HOME}"


def own_seat(name):
    """That exact seat on agentkit's own server, live or retained dead, else None.

    Asks tmux only for `={name}:` -- never a server listing and never the legacy server --
    and stays conservative on any failed, malformed or ambiguous read.
    """
    if not isinstance(name, str) or not name or any(ch in name for ch in (":", "\n", "\r", "\t")):
        return None
    socket = socket_name()
    rc, out = tmux_out("list-panes", "-s", "-t", f"={name}:", "-F",
                       f"{_SESSION_FIELDS}\t{_HOME_PATH}\t#{{pane_pid}}\t#{{pane_dead}}",
                       socket=socket, utf8=True, errors="surrogateescape")
    if rc != 0 or not out:
        return None
    live_pids, row = [], None
    for line in out.split("\n"):
        parts = line.split("\t")
        if len(parts) != 9:
            return None
        sname, path, created, attached, mark, sid, home_raw, pid_raw, dead_flag = parts
        if sname != name or not re.fullmatch(r"\$[0-9]+", sid) or dead_flag not in ("0", "1"):
            return None
        session = (path, created, attached, mark, sid, home_raw)
        if row is None:
            row = session
        elif row != session:
            return None
        if dead_flag == "0":
            if not re.fullmatch(r"[1-9][0-9]{0,9}", pid_raw):
                return None
            pid = int(pid_raw)
            if pid > 2**31 - 1:
                return None
            live_pids.append(pid)
    if row is None:
        return None
    path, created, attached, mark, sid, home_raw = row
    try:
        if home_raw and (os.path.realpath(printed_path(home_raw))
                         != os.path.realpath(os.path.expanduser("~"))):
            return None
        found = _session_row(name, path, created, attached, False, sid)
    except (UnicodeError, ValueError):
        return None
    found["exited"] = not live_pids
    if mark != "1":
        with look.aside():
            if name not in seated(socket, {name: (sid, mark)}, panes={name: live_pids}):
                return None
    return found


def open_seat(name):
    """That exact seat if it is open on agentkit's own server, else None."""
    seat = own_seat(name)
    return None if seat is None or seat["exited"] else seat


def sessions():
    """Every seat tmux is holding, agentkit's own server first and the legacy ones after.

    The toolkit's server is the toolkit's, so every agent on it is a seat -- including one made
    by hand with `tmux new`, which is listed with no models rather than not at all -- and what
    runs no agent there, or runs in a session a seat started, is not (see `seated`).  The user's
    default server is theirs, so only what carries agentkit's own mark is taken from it: the
    seats started before the toolkit had a server of its own.  Those are `legacy`; they attach
    where they are, and no new one is ever made there.
    """
    finding = _FINDING.get()
    _FINDING.set(None)   # taken before any ask, so a listing one of them starts is a whole one
    ours = server_sessions(None, False, False, finding)
    names = {s["name"] for s in ours}
    legacy = [s for s in server_sessions("", True, True) if s["name"] not in names]
    return sorted(ours + legacy, key=lambda s: s["name"])


def find(name):
    """The seat by that exact name.  tmux targets below are `=name` for the same reason."""
    name = config.normalize_session(name)
    token = _FINDING.set(name)
    try:
        found = sessions()
    finally:
        _FINDING.reset(token)
    first = named(name, [s["name"] for s in found])
    return next((s for s in found if s["name"] == first), None)


def named(name, names):
    """Of those session names, the one `find(name)` takes: the first that is `name` but for
    whitespace, else, where `name` has spaces, the dashed one it was started under."""
    exact = next((n for n in names if config.normalize_session(n) == name), None)
    if exact is not None or " " not in name:
        return exact
    dashed = session_name(name)
    return dashed if dashed in names else None


def on_own_server(session):
    """Is this seat on agentkit's own tmux server, the only one anything here writes to?

    The others are the user's, from before the toolkit had a server of its own; no option,
    no bar and no title is ever set on them.
    """
    return not session.get("legacy")


def watching(name):
    """Is anyone in that seat?  A seat whose harness has exited answers for nothing."""
    session = find(name)
    return bool(session) and not session.get("exited")


def ghost(name, record):
    """A seat only its record still holds: gone from tmux, resumable from the conversation;
    `closed` is when the owner stopped it (`cmd_stop`), None for one tmux lost on its own."""
    from . import watch   # here, not at the top: watch imports this module
    return {"name": name, "path": record.get("cwd", ""),
            "created": record.get("created") or record.get("seen") or int(time.time()),
            "attached": False, "exited": False, "legacy": False, "resumable": True,
            "closed": watch.seat_stopped_at(name)}


def listing(reconcile=True):
    """Every seat the menu offers: the ones tmux holds, and the ones only their record does.

    A seat whose tmux instance is gone is not a seat that never was -- the orchestrator's
    conversation is still in its harness's own store, and the record here says which one -- so
    it keeps its row, and its number opens the conversation where it stopped.  A seat the owner
    stopped is offered whether or not its harness can resume it (`cmd_stop`), its row on the
    menu's past screen: that is what `x` removes it by, and what keeps its name taken.
    A record whose harness keeps its row without owning anything -- `[conversation]
    always_offered`, because there ownership is evidence and not a field -- keeps it with that
    harness's own fresh-start explanation.

    `reconcile=False` is the reading one: deciding what a seat is may not rewrite its record
    on the way, so it takes the records exactly as they stand and infers no project for an old
    one.  The names and their order (`numbered`) are the same either way, which is what keeps a
    seat's number the same on every screen.
    """
    found, cfg = sessions(), loaded()
    kept = records(cfg=cfg) if reconcile else config.session_records()
    names = {s["name"] for s in found}

    def keeps_past(record):
        # One moved to another model and ended before its first turn there owns no conversation of
        # that harness's yet; it opens with its past all the same, its `handover`.
        return (resumable(record, cfg=cfg)
                or bool(record.get("left") and not record.get("conversation")))

    for session in found:
        record = kept.get(session["name"], {})
        plugin = seat_plugin(record, cfg=cfg)
        if session.get("exited") and plugin.always_offered:
            session["resumable"] = keeps_past(record)
            if not session["resumable"]:
                session["restart"] = plugin.restart_word(record) or "starts fresh"
            else:
                session.pop("restart", None)
    ghosts = []
    for name, record in kept.items():
        if name in names:
            continue
        plugin = seat_plugin(record, cfg=cfg)
        owned = keeps_past(record)
        row = ghost(name, record)
        if owned or row["closed"] or plugin.always_offered or needs_owner(name):
            row["resumable"] = owned
            if not owned:
                row["restart"] = plugin.restart_word(record) or (
                    "starts fresh" if row["closed"] else "starts fresh; unread question retained")
            ghosts.append(row)
    found = found + ghosts
    projects = (session_projects(kept) if reconcile else
                {name: record.get("repo") for name, record in kept.items()})
    for session in found:
        session["repo"] = projects.get(session["name"])
    return numbered(found, kept)


def live_seat(name, here, pane):
    """(its number, that seat) where `pane` on the server at `here` is in it, else (None, None).

    A seat recorded on agentkit's own server is answered from one tmux ask, reading no other
    seat: which server and session hold the pane, the session's facts and whether the pane has
    exited all come from the same moment, so a pane that closed, moved or timed out between
    asks is never taken for a live seat.  Its number, which only a gone seat's reason names, is
    left to whoever needs it (`watch.session_state`).  A tmux that answers only who holds the
    pane, as the suite's stand-ins do, has the record say the rest.  An exited pane, kept by
    `remain-on-exit`, and every other seat are found, numbered, in `listing`.
    """
    name = config.normalize_session(name)

    def owns(socket):
        return tmux_out("display-message", "-p", "-t", pane, "#{socket_path}\t#{session_name}",
                        socket=socket) == (0, f"{here}\t{name}")

    if Path(here).name == socket_name() and (record := config.session_record(name)) is not None:
        rc, out = tmux_out("display-message", "-p", "-t", pane,
                           "#{socket_path}\t#{session_name}\t#{session_path}\t#{session_created}"
                           "\t#{session_attached}\t#{pane_dead}", socket=socket_name())
        parts = out.split("\t")
        if rc or not (parts[:2] == [here, name] and len(parts) in (2, 6)
                      or not out and owns(socket_name())):
            return None, None
        if len(parts) < 6 or parts[5] == "0":
            seat = {"name": name, "path": record.get("cwd", ""),
                    "created": record.get("created") or int(time.time()), "attached": False,
                    "exited": False, "legacy": False, "resumable": False,
                    "repo": record.get("repo")}
            if len(parts) == 6:
                with suppress(ValueError):
                    seat["created"] = int(parts[3])
                seat.update(path=parts[2], attached=parts[4] not in ("", "0"))
            return None, seat
    return next(((number, session) for number, session in enumerate(listing(reconcile=False), 1)
                 if session["name"] == name and owns(seat_socket(session))), (None, None))


def numbered(found, kept):
    """`found` in the order its numbers go, 1 first: the seats the owner has not stopped as the
    menu lists them -- projects by name, the seats filed under none last (`home_key`), and under
    each its seats in the order they were made -- then the stopped ones the same way, for the past screen.  No seat's place hangs on its word
    or on which other seats there are, so its number is its place on the screen, and one made,
    stopped or removed moves only the ones after it.  When a seat was made is its record's, from
    its first launch (`kept`): tmux's own is when its instance last started."""
    made = {s["name"]: (kept.get(s["name"]) or {}).get("created") or s.get("created") or 0
            for s in found}
    homes, stands = {}, listed() if found else {}

    def home(session):            # the project the menu files the seat under, by its heading
        repo = session.get("repo")
        if repo not in homes:
            homes[repo] = home_key(checkout_of(repo, stands=stands))
        return homes[repo]
    return sorted(found,
                  key=lambda s: (bool(s.get("closed")), home(s), made[s["name"]], s["name"]))


def checkouts(stands=None):
    """Named checkouts directly under ~/code, including git worktrees (.git is a file), and
    agentkit's own checkout ~/agentkit, which lives beside ~/code rather than in it. A
    worktree added from another of them is not listed: `checkout_of` files it under that
    one, and a second clone at ~/code/agentkit under agentkit's own.  `stands` is what
    `listed` answered for the read asking."""
    return sorted(set((listed() if stands is None else stands).values()),
                  key=lambda path: path.name)


_LISTED_DIRS = contextvars.ContextVar("orch._LISTED_DIRS", default=None)


def listed():
    """{every checkout that stands for a project: the project's checkout}, a second clone of
    agentkit standing for agentkit's own (`checkouts`).  A repository's own checkout stands
    for it, and so does agentkit's, whatever its layout; a worktree of a repository that
    one stands for is not listed."""
    found = ([path for path in config.CODE.iterdir() if path.is_dir() and (path / ".git").exists()]
             if config.CODE.is_dir() else [])
    own = update.agentkit_dir()
    dirs = {path: git_dirs(path) for path in (*found, own)}
    if (seen := _LISTED_DIRS.get()) is not None:
        seen.update(dirs)
    stands = {path for path, known in dirs.items()
              if known and (not known[1] or path == own or path.name == own.name)}
    mains = {dirs[path][0] for path in stands}
    found = [path for path in found if path in stands or not (dirs[path] and dirs[path][0] in mains)]
    if (own / ".git").exists() and all(path.resolve() != own.resolve() for path in found):
        return {path: own if path.name == own.name else path for path in (*found, own)}
    return {path: path for path in found}


def git_in(path, *args, env=None):
    """(exit code, output) of git run in the checkout at `path`, the code None when it could
    not run.

    Git looks for the repository at `path` alone, never above it, and nothing of git's own
    environment (`GIT_*`) comes along: an inherited repository, index, object store or
    setting would answer for another checkout.
    """
    clean = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    clean["GIT_CEILING_DIRECTORIES"] = os.fsdecode(os.path.dirname(os.path.abspath(path)))
    try:
        proc = subprocess.run(["git", *args], cwd=path, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=30, env={**clean, **(env or {})})
    except (OSError, subprocess.TimeoutExpired):
        return None, b""
    return proc.returncode, proc.stdout


def git_dirs(path):
    """(the repository's common git directory, whether `path` is a worktree added from
    another checkout) of the checkout at `path`, or None when it is none.

    A plain `.git` directory with no `commondir` is a repository's own checkout; for anything
    else -- a `.git` file, a link, a worktree's git directory -- git itself is asked, looking
    no higher than `path`, so every layout and path it accepts reads the same here.  An open
    screen's reads ask once in `open_runs.CEILING`: one per read per worktree was 80 processes
    in 170 s on a host.
    """
    dot = Path(path) / ".git"
    try:
        if not os.path.lexists(dot):        # no checkout here, whatever encloses it
            return None
        if dot.is_dir() and not dot.is_symlink() and not (dot / "commondir").exists():
            return dot.resolve(), False
    except OSError:
        return None
    def ask(*flags):
        code, out = git_in(path, "rev-parse", "--path-format=absolute", *flags)
        return None if code != 0 else out.removesuffix(b"\n").split(b"\n")

    def answer():
        lines = ask("--git-dir", "--git-common-dir")
        if lines is not None and len(lines) != 2:   # a path holding a newline: one at a time
            lines = [b"\n".join(one) if one is not None else None
                     for one in (ask("--git-dir"), ask("--git-common-dir"))]
        if lines is None or None in lines:
            return None
        gitdir, common = (Path(os.fsdecode(line)).resolve() for line in lines)
        return common, gitdir != common
    # one question however it is spelled: `listed` keeps a linked ~/code, `checkout_of` resolves it
    return look.held(os.path.realpath(path), open_runs.CEILING, answer)


def checkout_of(repo, stands=None):
    """The checkout a repo path *is*, or None when it is none of them.

    A project is a named checkout under `~/code` or agentkit's own, so only a repo
    that is one of `checkouts()` names one: a throwaway repo under ~/.agentkit/tmp, any
    other path outside ~/code and an unset repo are all no project. A git worktree added
    from one of them is that one, wherever it lies.
    A path under ~/code named like agentkit's own is agentkit's own: a second clone of a
    project is that project, never another heading with the same name.
    `stands` is what `listed` answered for a read filing many repos, so that read looks at
    ~/code once: each look asks git about every worktree there.
    """
    if not repo:
        return None
    try:
        path = Path(repo).resolve()
    except (OSError, ValueError):
        return None
    found = listed() if stands is None else stands
    for checkout, project in found.items():
        try:
            if checkout.resolve() == path:
                return project
        except OSError:
            continue
    dirs = git_dirs(path)
    if dirs and dirs[1]:
        added = next((project for checkout, project in found.items()
                      if (git_dirs(checkout) or (None,))[0] == dirs[0]), None)
        if added:
            return added
    if path.parent == config.CODE.resolve():
        return next((project for project in found.values() if project.name == path.name), None)
    return None


def cwd_project(cwd):
    cwd = Path(cwd).resolve()
    return next((checkout for checkout in map(checkout_of, [cwd, *cwd.parents]) if checkout),
                None)


def project_name(repo, fallback="no project"):
    return Path(repo).name if repo else fallback


def home_key(checkout):
    """Where the seats filed under `checkout` sort on the menu: projects by name, then the seats
    filed under none, which are not yet where they will be."""
    return checkout is None, project_name(checkout), str(checkout or "")


def session_projects(kept):
    """Infer old records once, from launched runs; ties use the checkout's name."""
    from . import menu  # here, not at the top: menu imports this module
    missing = {name for name, record in kept.items() if "repo" not in record}
    votes = {name: Counter() for name in missing}
    if missing:
        for directory in run_record.run_dirs():
            state = run_record.read_state(directory) or {}
            if menu.smoke_run(state):
                continue
            name = transitions.launched_session(state)
            repo = state.get("repo")
            if name in votes and isinstance(repo, str) and repo:
                votes[name][repo] += 1
        for name, counts in votes.items():
            repo = min(counts, key=lambda repo: (-counts[repo], project_name(repo), repo)) if counts else None
            config.update_session(name, repo=repo)
            kept[name] = {**kept[name], "repo": repo}      # a record is every reader's
    return {name: record.get("repo") for name, record in kept.items()}


def file_projectless(found, runs):
    """File each seat in `found` with no project under the one its runs vote for.

    A seat not yet filed by its orchestrator stays under no project until one of its runs
    votes.  `runs` are the run records the menu's draw or the tick has read anyway, so no
    run.json is read twice.  `handback.join_session_project` files it under its lock, and a seat
    with no record is left alone.
    """
    from . import handback
    orphans, resolved = {session["name"]: [] for session in found if not session.get("repo")}, {}
    if orphans and runs:
        for state in runs:
            try:
                orphans.get(transitions.launched_session(state, resolved), []).append(state)
            except config.Error:
                continue
    filed = False
    for session in found:
        states = orphans.get(session["name"])
        if states and handback.session_vote(session["name"], states, resolved=resolved):
            session["repo"] = handback.join_session_project(session["name"], states)
            filed = True
    if filed:                     # a seat filed takes its number from its place in its project
        found[:] = numbered(found, config.session_records())


BACK = object()  # Esc at a new-seat question: back to the menu, nothing created


def _seat_read(prompt):
    """One stripped line for a new-seat choice: Enter and the end of input take the default.

    Through `terminal.readline` like every other question the menu asks, because the screen
    that asked this one is waiting on the same stdin and must not find its next key gone.
    """
    answer = terminal.readline(prompt)
    if not sys.stdout.isatty():
        print()
    return "" if answer is None else answer.strip()


def alias_names(names=None):
    """The names a rename still leads from, which no new seat may take.

    `ak orch rename`'s pointer: the seat that was renamed still carries its old name in
    $AGENTKIT_SESSION, so a new seat under that name would inherit its notifications and its
    model selection.  A pointer is in the way for as long as it leads somewhere -- to a session,
    to a record, or nowhere it can work out -- and free the moment it leads nowhere, which is
    what happens when the seat it led to is stopped or swept.  This is the one rule the menu
    and `create` both go by, so that they cannot disagree about whether a name is free.
    """
    aliases = config.session_aliases()
    if not aliases:
        return set()
    names = {s["name"] for s in listing()} if names is None else names
    kept = config.session_records()       # which records there are: no harness need reconcile
    return {old for old, target in aliases.items()
            if target == old or target in names or target in kept}


def taken_names(found=None):
    """Every name a new seat may not have: one the menu lists, one a rename still leads from,
    one tmux holds for a session that is no seat, which `new-session` would refuse, and one whose
    record has a plan, listed or not, which `create` would delete.
    `found` is the listing a caller has in hand, the menu's last read."""
    names = {s["name"] for s in (listing() if found is None else found)}
    names |= {name for name in config.session_records()
              if name not in names and plan.path(name).exists()}
    return names | alias_names(names) | held_names()


def held_names():
    """Every session name agentkit's own tmux server holds, a seat's or not."""
    rc, out = tmux_out("list-sessions", "-F", "#{session_name}", socket=socket_name())
    return set(out.splitlines()) if rc == 0 else set()


def refuse_name(name, taken=None):
    """Refuse a new seat a name it may not have, the first thing `create` and its previews ask:
    none, one a rename still leads from (`alias_names`, `taken` its listing) or one tmux holds."""
    if not name:
        raise config.Error("a session needs a name")
    if name in alias_names(taken):
        raise config.Error(f"{name!r} is what the session {config.resolve_session(name)!r} used "
                           f"to be called, and the orchestrator in it still answers to it; "
                           f"pick another name")
    refuse_held(name)


def refuse_held(name):
    """Refuse a new seat a name tmux already holds, before its record or its card is touched.

    A watcher loop is no seat, but tmux will not start one beside it under the same name --
    and a record written first would make that watcher a seat.
    """
    if name in held_names():
        raise config.Error(f"tmux already holds a session named {name!r}, and it is no seat; "
                           f"pick another name")


def drop_aliases(name):
    """Forget the pointers a rename left leading to a seat that is gone.

    `ak orch rename foo bar` leaves `foo` pointing at `bar`, because the orchestrator in there
    was started as `foo` and hands that name to every `ak` it runs.  Once `bar` is stopped there
    is nobody left answering to either, so the pointer goes with the record it led to and `foo`
    is a name again -- rather than a file that outlives everything it referred to.
    """
    for old, target in config.session_aliases().items():
        if target == name:
            config.session_path(old).unlink(missing_ok=True)


def span(seconds):
    """A length of time in the one unit that says the most about it: `2d`, `3h`, `20m`, `45s`."""
    secs = max(0, int(seconds))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= size:
            return f"{secs // size}{unit}"
    return f"{secs}s"


def age(created):
    return span(time.time() - created)


def session_name(raw):
    """The name as it will be carried everywhere: by tmux, by the menu, by every message.

    Lowercased, with spaces and slashes -- and the `:` and `.` tmux reads as target syntax --
    turned into dashes, so that one answer is both a tmux session name and one component of its
    state file's path.  Cut to 40 characters, which is what a phone shows whole.  Empty is
    empty: the caller asks again rather than inventing a name.
    """
    name = re.sub(r"[^a-z0-9_-]+", "-", config.normalize_session(raw).lower())
    name = re.sub(r"-+", "-", name).strip("-")[:NAME_CAP].strip("-")
    return name


def typed_here():
    """A person is at this command's keyboard: agents run `ak` with no terminal on stdin."""
    return sys.stdin.isatty()


def seat_cwd():
    """Where a seat opened from the menu runs: ~/code, which is where the checkouts go."""
    config.CODE.mkdir(parents=True, exist_ok=True)
    return config.CODE


def tmux_text(text):
    """Literal text for a tmux option: `#` is what starts a format, so it is doubled."""
    return text.replace("#", "##")


def tmux_format_literal(text):
    """Literal text for a format tmux expands once: each run of `#` is doubled, but for one
    before a `[`: that is a style, which tmux leaves as written for the drawing to come."""
    return re.sub(r"(#+)(?![#\[])", r"\1\1", text)


def tmux_word(text):
    """One word of a tmux config line: single-quoted unless `'`, else double-quoted."""
    if "'" not in text: return f"'{text}'"
    for ch in ("\\", '"', "$", "#"): text = text.replace(ch, "\\" + ch)
    return f'"{text}"'


def tmux_literal(word):
    """Escape a trailing `;` so tmux CLI does not treat it as a command separator."""
    return word[:-1] + "\\;" if word.endswith(";") else word


def tmux_folder(path):
    """That folder as the -c of a command starting a pane takes it whole (`tmux_literal`), as
    -c is a format (`tmux_format_literal`)."""
    return tmux_literal(tmux_format_literal(str(path)))


def menu_key(word="#{mouse_status_range}"):
    """What Ctrl-b m does, which tells the menu `word`: the bar's word clicked, else none.  The
    owner, 21 Dec 2026: "When I am in a session and I do ctrl b m I go back to the main menu, the
    menu window in a session I dont want anymore".

    The client that pressed it ends.  The main screen that attached it (`attach`) is behind it in
    the same terminal and draws itself again, the seat the client was in lit (`left_seat`); a
    client with none behind it becomes one, through `sh`, as the server's own shell may be any."""
    ak = shlex.join([sys.executable, str(versions.live() / "bin" / "ak")])
    become = shlex.quote(f'test -n "${MENU_ENV}" || exec env {MENU_ENV}=1 {ak}')
    return (f"set-option -sF '{LEFT}#{{client_tty}}' '#{{session_name}}:{word}' ; "
            f"detach-client -E " + tmux_word(f"exec /bin/sh -c {become}"))


def job(verb):
    """A tmux command running `ak orch` on `verb` behind the server.  ak is named by its path, as
    in `menu_key`: the server's PATH may hold none.  `run-shell` draws a job's output, and its
    failure, over the pane, so the tick's log takes all of it and the job always succeeds."""
    from . import watch   # here, not at the top: watch imports this module
    ak = shlex.join([sys.executable, str(versions.live() / "bin" / "ak"), "orch"])
    log = shlex.quote(str(watch.log_path()))
    return "run-shell -b " + tmux_word(f"{tmux_text(ak)} {verb} >>{tmux_text(log)} 2>&1; true")


def left_seat():
    """The seat Ctrl-b m was last pressed in on this terminal, told once, or None, and the word of
    its bar clicked instead (`statusbar`), or ""; no seat's name has tmux's `:`."""
    try:
        option = LEFT + os.ttyname(0)
    except OSError:
        return None, ""
    rc, out = tmux_out("show-options", "-sqv", option, ";", "set-option", "-su", option)
    name, _, word = out.strip().partition(":") if rc == 0 else ("", "", "")
    return name or None, word


def tmux_conf():
    """Write agentkit's own tmux config file and return its path.

    Its own file, handed to tmux with `-f`, because the user's ~/.tmux.conf is theirs: nothing
    here reads it and nothing here writes to it.  It holds the bindings a seat needs --
    `Ctrl-b m`, back to the menu, and the arrows to its neighbours -- and nothing else, because
    everything else a seat wants is a session option, set on the session itself.

    `-f` is only read when the tmux command is the one that starts the server, so `start` also
    loads this file into a server that was already up, and the tick loads all of it but its
    `terminal-features` again (`set_hook_options`).  On agentkit's own server that is the
    whole of it; a key table and the global options belong to the server, so on the default
    server -- where the legacy seats are -- they reach the user's own sessions too.

    `hyperlinks` hands a link a harness prints (OSC 8) on to the owner's terminal, so a login's,
    wrapped over its rows, is one thing to click; tmux reads it as a terminal attaches, so
    one attached before this file was loaded gets the rows apart until it attaches again.
    """
    config.ensure_dirs()
    path = config.STATE / "tmux.conf"
    text = ("# written by `ak orch`; agentkit's own tmux config, never the user's ~/.tmux.conf\n"
            'set -as terminal-features ",*:RGB:hyperlinks:sync"\n' + server_conf())
    data = text.encode()
    try:
        if on_disk(path) != data:
            replace_file(path, data)
    except OSError as exc:
        raise config.Error(f"cannot write the tmux config {path}: {exc}") from exc
    return path


def server_conf():
    """The lines of `tmux_conf` that leave a server as they found it however often it loads
    them: every one but `terminal-features`, which `-a` adds to each time.

    `mouse on` is what makes a touch scroll on the phone scroll the session's output instead of
    sending arrow keys into the harness, and 50000 lines of history is what there is to scroll.
    `remain-on-exit` is here as well as on the session itself, because a seat whose harness
    exits in the moment it opens has to survive that too, and the file is read before it runs;
    so is what then brings it back (`hook_options`).  A session opens SEAT_SIZE, and returns to it
    once its last client leaves.
    """
    from . import seat_switch, statusbar     # here, not at the top: both import this module
    return ("set -g mouse on\n"
            "set -g history-limit 50000\n"
            "set -g remain-on-exit on\n"
            # keys that waited behind a key's work, as a second Ctrl-b Down does while the first
            # looks for its seat, come out within a millisecond: tmux would take them for pasted
            # text and type them into the seat; a paste that says it is one stays one
            "set -g assume-paste-time 0\n"
            f"set -g default-size {SEAT_SIZE}\n"
            + "".join(f"set -gq {option} {tmux_word(value)}\n"
                      for option, value in {**hook_options(), **look_options()}.items()) +
            "set -g allow-passthrough on\n"
            f"bind-key {MENU_KEY} {{ {menu_key()} }}\n"
            + seat_switch.bindings() + statusbar.bindings())


def hook_options():
    """The server's options that run ak: what brings back a seat whose harness ended without ak
    ending it, what puts the seat a client is in first (`front`), and what puts a seat's windows
    back to `SEAT_SIZE` once its last client leaves.

    tmux runs `pane-died` when a pane's program exits or is killed under `remain-on-exit`, and
    never for `respawn-pane -k` or `kill-session`, the ways ak ends one: so the owner's `/exit`,
    a crash and a kill from outside run `ak orch ended` (`cmd_ended`), and no relaunch or stop
    of ak's does.  Server-wide, because tmux 3.5 holds the hook per window, not per seat.
    A pane left dead says how to open it again, where tmux would say
    `Pane is dead`; a tmux before 3.3 has no option for that, and `-q` keeps it quiet.

    A client that detaches or switches away leaves the seat's window at its own terminal's size,
    because tmux keeps the last client's size after it goes; when another client is still on a
    different session, `client-detached` does not even name the session left behind.  So both
    hooks synchronously walk every detached seat (`MARK`, `session_attached == 0`) inside the
    server via `run-shell -C`, skipping windows set to `manual` or still sized by any unsuspended
    client (an attached session whose active window is this one under `aggressive-resize`, else
    any attached session holding it -- never `window_active_clients`, which counts suspended
    clients tmux excludes from sizing), resize each remaining window not at `SEAT_SIZE` back to
    it, and restore its prior `window-size` option (which `resize-window` flips to `manual`) --
    unsetting it where it was inherited (`set-option -woq` with a distinct non-manual probe takes
    only when no window option is set, without applying cached manual dimensions), or setting its
    explicit value back so policies like `smallest` are preserved.
    """
    width, height = SEAT_SIZE.split("x")
    front = job("front")
    # inside `run-shell -C`, tmux expands `#{S:...}` / `#{W:...}` into one guarded restore per
    # detached seat window not already SEAT_SIZE (empty expands to a silent no-op).  The inner
    # guard matches tmux's own sizing rule using `session_attached` (which excludes suspended
    # clients, unlike `window_active_clients`): active window of an attached session under
    # `aggressive-resize`, else any window of an attached session.  `set-option -woq` with a
    # distinct non-manual probe takes only when `window-size` was inherited, without applying
    # cached manual dimensions.
    active = "#{S:#{?#{&&:#{session_attached},#{==:#{window_id},__WID__}},1,}}"
    linked = "#{S:#{?#{session_attached},#{W:#{?#{==:#{window_id},__WID__},1,}},}}"
    unheld = f"#{{==:#{{?#{{aggressive-resize}},{active},{linked}}},}}"
    diff = f"#{{||:#{{!=:#{{window_width}},{width}}},#{{!=:#{{window_height}},{height}}}}}"
    resize = f"resize-window -t __WID__ -x {width} -y {height}"
    per_win = (
        f"if-shell -t __WID__ -F '#{{&&:{unheld},{diff}}}' {{ "
        f"set-option -woq -t __WID__ window-size __PROBE__ ; "
        f"if-shell -t __WID__ -F '#{{==:#{{window-size}},__PROBE__}}' "
        f"{{ {resize} ; set-option -wu -t __WID__ window-size }} "
        f"{{ {resize} ; set-option -w -t __WID__ window-size __WS__ }} "
        f"}} ; "
    )
    # escape format delimiters for the enclosing `#{?...,arm,}`, then splice the outer window fields
    probe = "#{?#{==:#{window-size},latest},largest,latest}"
    per_win = (per_win.replace("#", "##").replace(",", "#,").replace("}", "#}")
               .replace("__WID__", "#{window_id}").replace("__WS__", "#{window-size}")
               .replace("__PROBE__", probe))
    need = f"#{{&&:#{{!=:#{{window-size}},manual}},{diff}}}"
    restore = ('run-shell -C "'
               f"#{{S:#{{?#{{&&:#{{{MARK}}},#{{==:#{{session_attached}},0}}}},"
               f"#{{W:#{{?{need},{per_win},}}}},}}}}" + '"')
    left = f"{restore} ; {front}"
    # A session made, closed or renamed by a bare tmux command wakes the live hub at once, not at
    # its next list.  `if-shell -b`, not `run-shell -b`: tmux waits for its job before exiting,
    # even on closing the last session.  No mkdir: a HOME or STATE taken away stays away, and a
    # job can outlive `kill-server`.
    touch = shlex.join([sys.executable, "-S", "-I", "-c", "import contextlib, pathlib, sys\n"
                        "with contextlib.suppress(OSError): pathlib.Path(sys.argv[1]).touch()",
                        str(live_sync.seats_moved_path())])
    moved = "if-shell -b " + tmux_word(tmux_format_literal(f"{touch} >/dev/null 2>&1; true")) + " ''"
    return {"pane-died": job("ended #{q:session_name} #{pane_dead_time}"),
            "remain-on-exit-format": WAY_BACK,
            "client-attached": front,
            **dict.fromkeys(("client-detached", "client-session-changed"), left),
            **dict.fromkeys(("session-created", "session-closed", "session-renamed"), moved)}


def look_options():
    """What tmux itself marks in a seat -- copy mode's selection, a search's matches and its mark,
    its menu's pick, pane and box borders, the clock, the pane numbers -- in the look's colours, in
    the look kept as the lines are made (`terminal.kept_look`).  The server's defaults, so
    every window of every seat takes them, one opened by hand or linked in among them, and none
    is written over; a theme or colour kept since reaches the server at its next load.  A tmux
    before 3.2 has no copy mode's and one before 3.4 no menu's: `-q` keeps that quiet."""
    roles = terminal.kept_look()    # once: a menu keeping meanwhile mixes no two in one load
    text, selection, accent, ink, warning, border = (
        "#" + roles[role]
        for role in ("text", "selection", "accent", "on-accent", "warning", "border"))
    return {"mode-style": f"fg={text},bg={selection}",
            **dict.fromkeys(("copy-mode-match-style", "menu-selected-style"), f"bg={selection}"),
            "copy-mode-current-match-style": f"fg={ink},bg={accent}",
            "copy-mode-mark-style": f"fg={ink},bg={warning}",
            "pane-active-border-style": f"fg={accent}",
            **dict.fromkeys(("clock-mode-colour", "display-panes-active-colour"), accent),
            **dict.fromkeys(("pane-border-style", "popup-border-style"), f"fg={border}"),
            "display-panes-colour": border}


def set_hook_options():
    """`server_conf` on ak's own server, which one started before it last changed lacks: the
    hooks a seat comes back by, and the keys that leave it.  The
    default server never gets it (`on_own_server`); a server that is not up gets nothing.
    `source-file` runs each line on its own, so one a tmux refuses leaves the rest set."""
    tmux_out("source-file", "-", input=server_conf())


# Beside a launch's harness in its scope, from just before the harness starts: the harness is
# its parent, so its parent changing says the harness has ended, with no number to outlive it
# and whoever adopts it then.  The scope is stopped, with whatever the harness left running in
# it.  Its own session keeps the hangup a harness's end sends its terminal's group off it, and
# it is forked already ignoring that hangup: a harness can end before the fork first runs.  A
# hangup the shell ignored meanwhile left the terminal it had hung up, so the shell then ends
# itself the way that hangup would have, rather than start the harness on a closed pane.
SCOPE_ENDS = """\
import os, subprocess, sys, time
os.setsid()
while os.getppid() == int(sys.argv[1]):
    time.sleep(1)
subprocess.run(sys.argv[2:])
"""


def scope_ends(unit, systemctl="systemctl"):
    """The shell words that start `SCOPE_ENDS` in the background, for a shell in `unit` about
    to exec the work: its `$$` is then the work's own pid.  The stop is asked of `systemctl`."""
    from . import worker
    stop = [systemctl, "--user", "stop", "--no-block", f"{unit}.scope"]
    # marked_pids reads the environment at exec, and cleanup outlives the work.
    helper = shlex.join([sys.executable, "-I", "-c", SCOPE_ENDS])
    return (f'{{ unset {worker.RUN_MARKER}; exec {helper} "$$" {shlex.join(stop)}; }} '
            "</dev/null >/dev/null 2>&1 &")


def seat_command(name, cmd, socket=None):
    """The pane's command line: the harness, started inside a scope of its own in the seats slice.

    A pane is in whatever slice its server was started in, and a server already up -- started
    by hand, or before seats were placed -- is in none of agentkit's.  So the harness is put
    there as it starts, the way `in_slice` puts a server, rather than found and moved later.
    Every launch names a new scope, so a respawn never meets the one the last harness may
    have left behind.  The scope ends with the harness, by `SCOPE_ENDS` started in it first,
    and the harness keeps the pane's process, as the shell before it hands it over.  The stop is
    asked of the `systemctl` beside that `systemd-run`, one package.  The bus is the one
    `user_manager` found: a server started from cron never told its panes where it is.  Where
    no manager answers, the command runs plainly.

    tmux refuses a command longer than its 16 KiB message ("command too long"), and a harness
    that takes its rulebook as an argument (Grok's `--rules`, OpenCode's config) carries tens
    of KiB.  So the pane runs a launch file, which removes itself and execs the command: any
    length, and nothing left behind once the harness is up.  Each launch has a file of its own,
    so a pane that starts late removes its own, never the next launch's.  Its path comes back
    with the command: a caller whose pane tmux refuses removes it.
    """
    if user_manager():
        unit = f"agentkit-seat-{name}-{uuid.uuid4().hex[:8]}"
        run, *literal = seat_scope_run()
        ends = scope_ends(unit, str(Path(run).with_name("systemctl")))
        cmd = ["env", f"XDG_RUNTIME_DIR={bus_env()['XDG_RUNTIME_DIR']}",
               run, "--user", f"--slice={seat_slice_name(socket)}", "--scope",
               "--quiet", f"--unit={unit}", *literal, "--", "/bin/sh", "-c",
               "[ -t 0 ]; tty=$?; "
               f"trap '' HUP; {ends} "
               'trap - HUP; [ $tty = 1 ] || [ -t 0 ] || kill -HUP $$; exec "$@"', "sh", *cmd]
    path = config.seat_file("launch", name).with_suffix(f".{uuid.uuid4().hex[:8]}")
    # new-session -e can set a variable, but cannot remove one inherited from its server.
    # Clear absent overrides before the harness starts; the session is refreshed below too.
    absent = [key for key, value in seat_env(name, socket_name() if socket is None else socket).items()
              if value is None]
    unset = "unset " + " ".join(absent) + "\n" if absent else ""
    path.write_text('rm -f -- "$0"\n' + unset + 'exec ' + shlex.join(cmd) + "\n")
    return shlex.join(["sh", str(path)]), path


def seat_env(name, server):
    """A seat gets the caller's state and delivery boundary, not its server's old one, and no
    `ak`'s mark (`owner`), seat's tag or run's checkout (`versions.CODE_ENV`), whatever its server
    holds: it outlives the `ak` that opens it, and is no seat's side session.

    It names its server only where its HOME would not: a seat carrying `agentkit` took an `ak`
    opened inside it under a scratch HOME to the seats' server, past that HOME's own."""
    from . import notify
    values = {**config.PINS, "HOME": str(Path.home()), config.SESSION_ENV: name,
              SOCKET_ENV: None if server == home_socket() else server,
              owner.MARK: None, guard.TMUX_OWNER: None, versions.CODE_ENV: None}
    for key in sorted(config.state_env_names() | set(notify.ENV_NAMES)):
        if key not in values:
            values[key] = os.environ.get(key)
    return values


def pane_env(values):
    """Those values as the `-e` words a pane's command is started with, each taken whole."""
    return [arg for key, value in values.items()
            for arg in ("-e", tmux_literal(f"{key}={value or ''}"))]


def seat_environment(name, server, values, then=()):
    """Keep future panes in the same boundary as the harness: one tmux call, with `then`, the
    commands the caller has for the session besides."""
    rc, out = tmux_lists([*(["set-environment", "-t", f"={name}:",
                             *(["-r", key] if value is None else [key, tmux_literal(value)])]
                            for key, value in values.items()), *then], socket=server)
    if rc:
        raise config.Error(f"cannot set up the session {name}: {out}")


def start(name, cwd, cmd, started=lambda: None):
    """Create the seat detached with AGENTKIT_SESSION in its environment, and mark it as ours.

    `remain-on-exit` is what makes the seat outlive the orchestrator process: a harness that
    exits, crashes or is quit leaves the session, its scrollback and its name where they were,
    and comes back in that same pane by itself (`cmd_ended`) -- on the conversation it was
    launched with, or, for a seat that was never given one, fresh -- unless it ended inside its
    warm-up or the owner closed the seat; then its number opens it again.  Only `ak orch stop`
    ends a seat.
    """
    conf = tmux_conf()
    server = socket_name()
    values = seat_env(name, server)
    # First, into whatever server is already up: `-f` is read only by the command that starts
    # one, and `remain-on-exit` has to be in force before the seat exists, not a moment after --
    # a harness that exits as it starts would otherwise take the session with it.  On a server
    # that is not up this says so and does nothing, and `-f` below is what dresses that one.
    # Its answer is also what says whether this command is the one starting the server: only
    # that one can put the server in agentkit's slice.  The harness goes in either way.
    running = tmux_out("source-file", str(conf))[0] == 0
    command, launch = seat_command(name, cmd)
    rc, out = tmux_out("-f", str(conf), "new-session", "-d", "-s", name, "-c", tmux_folder(cwd),
                       *pane_env(values), command, path_shim=True,
                       unit=None if running else f"agentkit-seat-{name}")
    if rc != 0:
        launch.unlink(missing_ok=True)
        raise config.Error(f"tmux could not start the session {name} in {cwd}: {out}")
    try:
        started()
        # A server started as a systemd service writes its stdout to the journal, so tmux
        # itself expands the launched pane rather than handing its id back to this caller.
        seat_environment(name, server, values, then=[
            ["set-option", "-t", f"={name}:", MARK, "1"],
            ["set-option", "-F", "-t", f"={name}:", PANE_OPTION, "#{pane_id}"],
            ["set-option", "-t", f"={name}:", "remain-on-exit", "on"]])
        from . import statusbar   # here, not at the top: the bar's module imports this one
        statusbar.dress(name)
    finally:
        live_sync.touch_seats_moved()   # once dressed, or its dressing failed: the session is there


def unknown_term():
    """A replacement TERM when this box has no terminfo for the one in the environment, else None.

    tmux refuses a terminal it cannot describe -- "missing or unsuitable terminal" (seen from
    Ghostty as `missing or unsuitable terminal: xterm-ghostty`) -- so from a terminal whose
    terminfo was never installed here (Ghostty, kitty, Termius, anything new) it is not only
    the attach that fails: run from a tty, even `list-sessions` sets the terminal up first and
    refuses, and the menu then shows no seats for seats that are running.  `infocmp "$TERM"`
    is the check; when it fails the tmux command is run with TERM=xterm-256color.  The harness
    inside the session gets tmux's own TERM either way, so only this end is substituted.
    """
    term = os.environ.get("TERM")
    if not term or term == "xterm-256color":
        return None
    try:
        proc = subprocess.run(["infocmp", term], capture_output=True)
    except OSError:
        return "xterm-256color"  # no infocmp at all: assume the type is unknown here
    return None if proc.returncode == 0 else "xterm-256color"


_TERM_FIX = None


def fix_term():
    """Put a TERM tmux can work with in the environment, once, and return what to say about it."""
    global _TERM_FIX
    if _TERM_FIX is None:
        fallback = unknown_term()
        _TERM_FIX = ("" if not fallback else
                     f"note: this box has no terminfo for TERM={os.environ.get('TERM')}; "
                     f"tmux is run as {fallback}")
        if fallback:
            os.environ["TERM"] = fallback
    return _TERM_FIX


def seat_socket(session):
    """Which server holds that seat: agentkit's own, or -- for a legacy one -- the default."""
    return "" if (session or {}).get("legacy") else socket_name()


def inside(session):
    """Is this process a tmux client on the very server that seat is on?

    $TMUX names the socket the client is talking to, so this is what tells a switch-client
    (same server, no nesting) from an attach (another server, or no tmux at all).
    """
    tmux = os.environ.get("TMUX")
    if not tmux:
        return False
    return Path(tmux.split(",")[0]).name == (seat_socket(session) or "default")


def seen_by_user(name, session=None):
    """An interactive open records a baseline; reading a question does not answer it.
    `session` is the seat as the opener has it, which spares listing every seat again."""
    from . import notify, watch   # here, not at the top: watch imports this module
    try:
        name = config.resolve_session(name)
        session = find(name) if session is None else session
        if session and not session.get("exited"):
            # Cancel a tick already considering a nudge. An unanswered notice retains
            # its stop latch and row state; the generation alone is not acknowledgement.
            watch.forget(name, acknowledge=False, opening=True)
            watch.opened_now(name)      # `waiting for you` becomes `idle` from here on
            harness, _ = watch.seat_model(config.load(), name)
            notify.opened(name, lambda: watch.progress_output(harness, watch.pane_text(session)))
    except (config.Error, OSError, ValueError) as exc:
        print(f"WARN could not record opening {name}: {exc}", file=sys.stderr)


def attach(name, log=print, wait=False, session=None, entered=None):
    """Hand this terminal over to that session.  Never returns when it succeeds, unless `wait`.

    With no terminal to hand over -- a pipe, a script, the smoke suite -- there is nothing to
    attach to it: the session is running, and saying where it is is the whole answer.  `wait`
    is the menu's way in: it comes back when the user detaches, and the menu is drawn again.
    `session` is the seat as its caller has it listed, which spares asking tmux for it again.
    """
    name = config.resolve_session(name)
    session = find(name) if session is None else session
    socket = seat_socket(session)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        log(f"session {name} is running; attach it with "
            f"`{shlex.join(tmux_argv(socket, 'attach', '-t', name))}`")
        return 0

    def opened():
        seen_by_user(name, session)
        if entered:
            entered(session)

    if inside(session):
        # a client on this seat's own server: switch it, rather than nest one tmux in another
        rc, out = tmux_out("switch-client", "-t", f"={name}", socket=socket, client=True)
        if rc != 0:
            raise config.Error(f"cannot switch to the session {name}: {out}")
        opened()
        return 0
    note = fix_term()
    if note:
        log(note)
    cmd = tmux_argv(socket, "attach-session", "-t", f"={name}")
    env = tmux_env()      # $TMUX gone: from a client on another server this one nests on purpose
    opened()   # before the exec below, which never comes back here
    try:
        if wait:
            return subprocess.run(cmd, env={**env, MENU_ENV: "1"}).returncode
        os.execvpe(cmd[0], cmd, env)
    except OSError as exc:
        raise config.Error(f"cannot attach the session {name}: {exc}")


def resume(cfg, name, log=print, dry_run=False, wait=False, detached=False, hand_over=True,
           account=None, model=None, still=None, line=None, give=lambda: None, home=False,
           continuing=False):
    """Put the orchestrator back in a seat whose process is gone, and hand the terminal over.

    Two ways in, and the same ownership check either way. A seat tmux is still holding -- the
    harness exited under `remain-on-exit` -- gets its pane respawned, so the name, the
    scrollback and the window all stay where they were.  A seat tmux has lost is started again
    where it ran, out of its record.  The harness is handed the conversation id the record
    kept, and only that one, so what comes back is the seat's own conversation and never a
    stranger's.  A seat whose record names none -- one whose TUI could not be told an id, one
    from before any of this -- starts fresh under the same name, and owns whatever id the
    launcher can give it this time.  The owner's way in goes on with what the end cut off
    (`reopen`), as ak's own reopens do.

    `hand_over=False` is the same way in for a caller with no terminal -- a run whose seat is
    gone, the tick -- and it answers what came back instead of an exit code: "resumed" for
    the seat's own conversation, "fresh" for one under its name that has no past, and False
    for a seat that was live all along.

    `account` reopens even a live pane on that subscription, without changing its selection
    or surrendering its conversation, and is its home from then on where its provider lists
    the one it had no more (`config.lists`). Ordinary resumes keep the account already
    recorded while its provider lists it, else take `listed_login`'s, homed the same way.
    `model`, one of its harness, reopens it on that model instead, which its record takes with
    the login as a tick's move off its main does (`watch.continue_with`): keeping the one it ran
    in `back_to` where that holds none, and when it moved in `auto_moved_at`; `home` drops
    `back_to` and makes `account` its `home_account`.
    `still` is `_start_harness`'s.  `line`, such a caller's, is what the conversation, where it
    comes back with its past, opens on.  `continuing` says that move owes a continuation even
    when its harness takes no initial `line`, so a guarded move off a removed login still
    requires a real resume when neither login now answers `opened`.  `give` gives back the
    terminal a caller holds, before the seat is attached to it: once its harness is back, where
    it had none.
    """
    name = config.resolve_session(name)
    record = (config.session_records() if detached else records()).get(name) or {}
    session = find(name)
    if detached:
        if session:
            return 0       # automatic recovery never touches a surviving or legacy pane
        if not resumable(record):
            raise config.Error(f"{name}: conversation ownership is no longer verified")
    if session and not session.get("exited") and account is None:
        if not hand_over:
            return False
        give()
        return attach(name, log=log, wait=wait, session=session)
    if not session and not record:
        raise config.Error(f"no session {name!r} to resume and no record of one")
    selection = config.load_session(cfg, name, required=False)
    if not selection:
        raise config.Error(f"{config.session_path(name)} does not say which model held {name!r}")
    orchestrator, moves = model or selection["orchestrator"], False
    if orchestrator not in (listed := [*cfg["models"]]):
        # Its model left the list (the owner, 23 Dec 2026: "I don't want to use Fabel anymore"):
        # it goes on, with its past, on the main it stood in for, else on the one new seats take.
        main = selection.get("back_to")
        orchestrator = main if main in listed else cfg["defaults"]["orchestrator"]
        home, moves = True, config.model(cfg, orchestrator)["harness"] != seat_harness(record, cfg)
    if hand_over and not (detached or dry_run):
        if not moves:
            reopen(cfg, name, log=log, account=account, model=model, still=still)
        elif note := switch_orchestrator(cfg, name, orchestrator):
            raise config.Error(note)
        config.update_session(name, seen=int(time.time()))
        give()
        # the seat it just put a harness in: live now, whatever its row said before
        return attach(name, log=log, wait=wait,
                      session={**(session or {"name": name}), "exited": False})
    if moves:       # its owner's to make: a tick's reopen holds the state lock a move takes
        raise config.Error(f"{name}: its model left the list, and opening it moves it to {orchestrator}")
    harness = config.model(cfg, orchestrator)["harness"]
    recorded = seat_conversation(record, harness)
    provider = config.model(cfg, orchestrator)["provider"]
    if account is None and config.lists(cfg, provider, record.get("account")):
        account, homed = record.get("account"), {}
    else:
        if account is None:
            # its login signed out (`config.lists`): it opens on a listed one, as a move would
            account, (ok, why) = listed_login(cfg, orchestrator, usage.collect(cfg))
            if ok is False:
                raise config.Error(f"{name}: {account} cannot open a seat: {why}")
        else:
            if account not in (config.accounts(cfg, provider) or [config.DEFAULT_ACCOUNT]):
                raise config.Error(f"{name}: no {provider} account {account!r}")
            if (session and session.get("legacy")) or not resumable(record):
                raise config.Error(f"{name}: cannot change accounts without an owned conversation")
            if account != (record.get("account") or config.DEFAULT_ACCOUNT):
                ok, why = harness_plugin(harness).seat_auth(account, provider)
                if ok is not True:
                    raise config.Error(f"{name}: {account} cannot open a seat: {why}")
        homed = ({} if config.lists(cfg, provider, record.get("home_account"))
                 else {"home_account": account})
    # the directory it ran in, unless that is gone -- a run's worktree, a checkout since
    # deleted -- in which case the seat opens where a new one would rather than not at all.
    # Whether its harness has opened that conversation yet is still asked where it ran: a
    # harness's store outlives the directory it was written for.
    ran_in = Path(record.get("cwd") or (session or {}).get("path") or "")
    if detached and (not record.get("cwd") or not ran_in.is_dir()):
        raise config.Error(f"{name}: recorded directory is unavailable: {ran_in}")
    guarded = _removed_login_move(cfg, record, selection, session, provider, harness,
                                  account, recorded, still)
    unrecorded = guarded and not record.get("cwd")
    if unrecorded:
        # tmux's session path is where the seat started; its pane may have been respawned elsewhere
        server = seat_socket(session)
        pane = harness_pane(name, server)
        ran_in = pane and pane_folder(pane, server)
        if not ran_in:
            raise Kept(f"{name}: tmux names no directory its harness is in; kept")
    cwd = ran_in if ran_in.is_dir() else seat_cwd()
    held = config.at_efforts(cfg, record)      # at the seat's own efforts

    def opened_on(login):
        with for_seat(name):
            return bool(opened(harness, ran_in, recorded, login))

    with ExitStack() as stack:
        if guarded:
            source, target = guarded
            try:
                held_history, same_history = stack.enter_context(
                    harness_plugin(harness).hold_history(ran_in, recorded, source, target,
                                                        continuing=continuing))
                needs_resume = continuing or any((opened_on(source), opened_on(target))) or held_history
            except Exception as exc:
                raise Kept(f"{name}: could not check {harness} conversation history: {exc}") from exc
        with scratch(dry_run):
            if recorded:
                token = _KEEP_OPENED_ERROR.set(bool(guarded))
                try:
                    cmd, line, resumed = resume_command(held, orchestrator, recorded, ran_in,
                                                        seat=name, account=account, line=line)
                finally:
                    _KEEP_OPENED_ERROR.reset(token)
                if guarded and needs_resume and not resumed:
                    raise Kept(f"{name}: {harness} conversation {recorded} has no history to resume; kept")
                if resumed:
                    cmd = login_move(cmd, harness, record, account, line)
                conversation = recorded
            else:
                cmd, conversation = fresh_command(held, orchestrator, seat=name, account=account, cwd=cwd)
                line = resumed = None
        if guarded:
            caller_still = still

            def still(pane):
                if not caller_still(pane):
                    return False
                try:
                    if unrecorded and pane_folder(pane, server) != ran_in:
                        return False
                    ok = opened_on(target) if resumed else not (opened_on(source) or opened_on(target))
                    return ok and (same_history is None or same_history(resumed))
                except Exception:
                    return False
        where = "in the same window" if session else f"in {cwd}"
        log(f"orch: resuming {name} on {orchestrator} {where}"
            + (f" (conversation {recorded})" if recorded
               else " (a new conversation, with its past)"     # its rulebook names it
               if config.seat_file("handover", name).is_file()
               else f" ({harness_plugin(harness).fresh_words})"))
        if dry_run:
            print(shlex.join(cmd))
            return 0
        moved = ({} if orchestrator == selection["orchestrator"] else
                 {"orchestrator": orchestrator, "home_account": account, "back_to": None} if home else {
                     "orchestrator": orchestrator, "auto_moved_at": time.time(),
                     "back_to": selection.get("back_to") or selection["orchestrator"]})
        saved = []
        save = lambda: saved or (saved.append(1), config.update_session(name, **{**homed, **moved, "account": account}))
        launch(name, orchestrator, cwd, cmd, conversation, session, still, line=line, started=save)
    save()
    if hand_over:
        return 0           # detached: restarting is neither attaching nor reading the seat
    # an id handed over as one to open (`resume_command`) comes back with no past
    return "resumed" if resumed else "fresh"


def reopen(cfg, name, *, boot=None, line=None, **kw):
    """`resume`'s relaunch of that seat's ended harness, told what the end cut off
    (`watch.cut_off`), read before the relaunch moves its hook facts aside: as the first prompt
    where its conversation came back (`watch.relaunched`, so the tick types it for a harness
    that takes none), and owed, saying so, where it came back fresh, as the tick's reopen owes
    it (`watch.revive`).  A seat the owner closed or stopped ended on purpose: told nothing.
    The boot pass already read `line` to decide whether to reopen the seat. A fresh launch
    there carries only a prompt that was still waiting to go in before the reboot.
    """
    from . import watch   # here, not at the top: it imports this module
    at = time.time()
    if not boot:
        line = None if watch.seat_ended_by_owner(name) else watch.cut_off(cfg, name)[1]
    watch.asking_again(name, line)
    paused = config.paused(name)
    # A harness may have no history yet precisely because its first prompt is still waiting.
    pending = line and watch.marked_line(name)
    back = resume(cfg, name, hand_over=False, line=None if paused else line, **kw)
    if back == "fresh":
        if line and not (boot or pending):
            watch.owe_line(name, None, {"line": line + watch.FRESH_NOTE})
        line = pending
    if line and back:
        deferred = paused or back == "fresh"
        watch.relaunched(name, watch.seat_model(cfg, name)[0], line, at, boot,
                         launched=False if deferred else None, tick=not (boot or deferred))
    return back


# --- the conversation a seat holds ------------------------------------------
#
# Claude owns its launcher-issued id, following replacements from its own process's hooks.
# Codex owns only its launch hook's recorded thread.
# OpenCode owns the session its seat followed a prompt into, kept in that launch's receipt.
# Muse holds the session in its launch receipt until its own hook claims one.
# Cwd and timestamps never establish ownership.


def opened(harness, cwd, conversation, account=None):
    """Has that harness opened the conversation the seat was given, where the login `account`
    it launches on reads them?

    Not a question of which conversation is the seat's -- that was settled by the launcher --
    only of whether the harness has written this one down yet, which is its plugin's to answer
    because only that harness knows where it keeps them.  A store nothing here knows is taken at
    its word: the id came from a launch, so it stands.
    """
    return harness_plugin(harness).opened(cwd, conversation, account)


def seat_harness(record, cfg=None):
    """The harness that seat's conversation is on: its model's, on the list or off it since."""
    try:
        return config.model(loaded() if cfg is None else cfg,
                            record.get("orchestrator"))["harness"]
    except config.Error as exc:
        if was := config.removed_harness(loaded() if cfg is None else cfg, record.get("orchestrator")):
            return was
        # its model left the config: its conversations are still on disk, but no harness ak
        # knows reads them, so inside `strictly` they are unread, never empty
        unread(ValueError(str(exc)))
        return None


def seat_plugin(record, cfg=None):
    """The harness plugin behind that seat: every hook, defaulted where it declares none.
    `cfg` spares a caller going over every seat a read of the config for each."""
    return harness_plugin(seat_harness(record, cfg=cfg))


def loaded():
    """The config, or one naming no model where it does not read, for a pass over every seat to
    read once (`look`): each seat's harness is then what a read of its own would have found."""
    try:
        return look.once("config", config.load)
    except config.Error:
        return {"models": {}}


def records(cfg=None):
    """Let each harness reconcile its own evidence before anything claims a seat is resumable:
    of the record as it stands under its lock, where `harness.claim` moves a seat, so a read from
    before a move never writes back the conversation the seat left."""
    kept = config.session_records()
    for name, record in kept.items():
        reconcile = seat_plugin(record, cfg=cfg).reconcile
        if any(record.get(key) != value for key, value in reconcile(record).items()):
            kept[name] = config.update_session(name, reconcile) or record
    return kept


def resumable(record, cfg=None):
    """A conversation its harness owns: a launcher-issued id, or evidence of its own."""
    plugin = seat_plugin(record, cfg=cfg)
    cwd = record.get("cwd")
    return bool(plugin.resumable(record, cwd, plugin.conversation(record, cwd)))


def seat_conversation(record, harness=None):
    """The conversation that seat's harness says it owns, and never a guess at one."""
    plugin = harness_plugin(harness) if harness else seat_plugin(record)
    return plugin.conversation(record, record.get("cwd"))


def _removed_login_move(cfg, record, selection, session, provider, harness, account, recorded, still):
    """`(source, target)` when `resume` automatically moves a live pane with an owned conversation
    off a removed login to another login on the same provider and harness, else None.  An absent
    `accounts` list means only the usual login exists here."""
    if not (still and session and not session.get("exited") and recorded):
        return None
    source, target = record.get("account") or config.DEFAULT_ACCOUNT, account or config.DEFAULT_ACCOUNT
    listed = config.accounts(cfg, provider) or [config.DEFAULT_ACCOUNT]
    if source == target or source in listed:
        return None
    try:
        prior = config.model(cfg, selection["orchestrator"])
    except config.Error:
        return None
    return (source, target) if (prior["provider"], prior["harness"]) == (provider, harness) else None


def resume_command(cfg, model, conversation, cwd, seat=None, account=None, line=None):
    """(command, line, resumed): the TUI command for a seat coming back on the conversation it
    owns, the line it opens on, `line`, and whether it resumes that conversation.

    Its harness may never have opened one under that id, and then the id is handed over as one
    to open instead of one to resume, with no line: it has no turn to go on with, unless its
    harness cannot be told one to open.  The seat keeps what it owns either way.
    """
    harness = config.model(cfg, model)["harness"]
    launch_cwd = cwd if Path(cwd).is_dir() else seat_cwd()
    with for_seat(seat):
        rulebook = write_rulebook(seat or "")
        try:
            present = opened(harness, cwd, conversation, account)
        except Exception as exc:
            if _KEEP_OPENED_ERROR.get():
                raise Kept(f"{seat or model}: could not check {harness} conversation history: {exc}") from exc
            raise
        if not present:
            fresh = command(cfg, model, conversation, fresh=True, account=account,
                            rulebook=rulebook, cwd=launch_cwd)
            if fresh:
                return fresh, None, False
        return command(cfg, model, conversation, account=account, rulebook=rulebook, line=line,
                       cwd=launch_cwd), line, True


def login_move(cmd, harness, before, account, line):
    # This launch knows it changed logins, so its permission to copy needs no mark in the record.
    if ((before.get("account") or config.DEFAULT_ACCOUNT) != (account or config.DEFAULT_ACCOUNT)
            and config.manifest(harness).get("login_move")):
        return ["env", f"{config.LOGIN_MOVE_ENV}={line or ''}", *cmd]
    return cmd


def name_receipts(name):
    """Write into each of that seat's typing receipts the conversation its launch's evidence
    names now (`Harness.went_into`), before a launch replaces that evidence."""
    path = config.seat_file("input", name)
    kept = list(entries(path))
    named = [{**sent, "conversation": harness_plugin(sent.get("harness")).went_into(sent)}
             for sent in kept]
    if named != kept:
        replace_file(path, "".join(json.dumps(sent, ensure_ascii=False) + "\n"
                                   for sent in named).encode())


def launch(name, model, cwd, cmd, conversation, session=None, still=None, line=None,
           started=lambda: None):
    """Put the harness in the seat, and write down the conversation it was launched with.

    `session` is an exited pane to respawn.  `started` is called once the new harness runs:
    what fails after is raised once the launch has written that harness down.  What a launch
    owns is the harness's to write down -- a launcher-issued id by default -- and whatever else
    its plugin needs for that, Codex's per-invocation receipt among them, is carried into the
    command as environment.
    `line`, the one `cmd` opens on, gets the seat's typing receipt before the harness is up,
    where its harness takes it as its first prompt (`takes_line`), as a line ak types does
    (`watch._send_line`): the owner's messages leave it out.  A veto before the new harness
    runs (`Kept`), or a failure readying `session`'s pane before its respawn is asked, retracts
    that receipt so an identical owner message on the old seat is kept; a started harness or an
    uncertain start failure keeps it.
    `still`, `_start_harness`'s, keeps a seat gone as it is, touching nothing: no harness is
    left in it to replace.  So it keeps one on the owner's own server (`on_own_server`), which
    its freeze would set an option on, and whose pane ids its last look, reading ak's, can
    share: one found by a name the seat that was to move no longer holds.
    """
    if still and not session:
        raise Kept(f"{name} closed as its harness was to be replaced; kept closed")
    if still and not on_own_server(session):
        raise Kept(f"{name} is on the owner's own tmux server; kept")
    repository = git_dirs(cwd)
    plugin = seat_plugin({"orchestrator": model})
    from . import notify, watch
    # The rulebook this launch hands its harness, written down before the harness is up: its
    # first prompt may already be offered a newer one, which nothing after may wipe.  Under
    # the seat's lock, so a rename going on keeps its record; a launch whose harness never
    # starts puts the record back, since the harness that read the old one is still there.
    kept = ("rulebook_sha", "rulebook_told", "rulebook_read")
    with notify.session_lock(name) as current:
        if repository:
            gitcall.no_auto_gc(cwd)
        name_receipts(current)
        # Whatever a claim (`harness.claim`) writes once this launch has read the record and
        # written its own is where the harness still running went on to: a launch put back
        # leaves it, and puts back only the rest.
        with claims():
            before = config.session_records().get(current) or {}
            env = plugin.launched(current, cwd, conversation)
            wrote = config.session_records().get(current) or {}
        if env:
            cmd = ["env", *(f"{key}={value}" for key, value in env.items()), *cmd]
        facts = config.hook_facts_path(current)
        last = None     # a .last on disk may belong to a killed launch
        up, failed = [], None   # `up` holds True once the new harness runs
        try:
            try:
                handed = config.rulebook_digest(config.rulebook_path(name).read_bytes())
            except OSError:
                handed = None
            read = ({"conversation": conversation}
                    if conversation and plugin.first_turn_rulebook else None)
            config.update_session(current, rulebook_sha=handed, rulebook_told=None,
                                  rulebook_read=read)
            # What the last harness's hooks said it was doing is not what this one is doing: a
            # seat that went mid-turn, or with a question up, read `working` or `needs you` until
            # its first Stop.  Gone before this harness can write its first, and back if it never
            # runs.  Moved aside and linked back, never read, removed and written: the running
            # harness's hooks publish by rename without this lock, and a fact one lands meanwhile
            # is the one kept.
            def aside():
                nonlocal last
                backup = facts.with_suffix(".last")
                # An interrupted restore can leave both links. Renaming one over the other
                # would do nothing, so drop the link the hooks never write.
                with suppress(FileNotFoundError):
                    if backup.samefile(facts):
                        backup.unlink()
                with suppress(FileNotFoundError):
                    last = facts.replace(backup)
                return True

            if not still:
                aside()
            with ExitStack() as receipt:
                retract = None
                if line and takes_line(plugin.name):
                    sent = plugin.receipt(config.session_records().get(current) or {},
                                          conversation, line)
                    retract = receipt.enter_context(input_receipt(current, sent))
                try:
                    # a live harness replaced unasked is last looked at with its own facts in place
                    _start_harness(name, cwd, cmd, session,
                                   lambda: up.append(True) or started(),
                                   still and (lambda pane: still(pane) and aside()),
                                   lambda: retract and receipt.callback(retract))
                except BaseException as exc:
                    # Neither truncating nor closing the receipt may mask the original error.
                    if retract and not up and isinstance(exc, Kept):
                        receipt.callback(retract)
                    with suppress(OSError):
                        receipt.close()
                    raise
        except BaseException as exc:
            failed = exc    # if already up, raised once the running harness is written down
            if not up:
                # the harness that read the old one stays, and goes on writing to its own receipt
                plugin.retire(config.session_records().get(current) or {})
                with claims():
                    now = config.session_records().get(current) or {}
                    config.update_session(current, **{
                        key: before.get(key) for key in (*LAUNCH_KEYS, *kept)
                        if key in kept or now.get(key) == wrote.get(key)})
                raise
        finally:
            if last is not None:
                # The watcher sees only the escaping error. Keep a failed record rollback
                # visible even if putting back the running harness's facts also fails.
                pending = sys.exception() if failed is not None and not up else None
                try:
                    if pending is not None:
                        with suppress(FileExistsError):     # its hooks wrote a newer fact
                            os.link(last, facts)
                    last.unlink(missing_ok=True)
                except OSError as exc:
                    if pending is not None and pending is not failed:
                        raise config.Error(f"could not restore session ({pending}) "
                                           f"or hook facts ({exc})") from exc
                    raise
        # The moment from which an answer is this harness's (watch.follow_model): the one it
        # replaces was sent SIGHUP and its terminal closed when the respawn returned.
        config.update_session(current, launched=time.time())
        # No move's line is left for it: it runs at the record's model already.  Under this lock,
        # as such a line names the last harness's pane, which a new server may give another seat.
        for owed in watch.seat_read(current).get("owed_lines") or ():
            if owed.get("switch"):
                watch.owe_line(current, owed)
        # An earlier launch's untyped mark is not for this pane; cleared under the typing lock.
        watch.seat_write(current, midturn=None)
    plugin.retire(before)   # its harness is gone now, replaced by this one
    if plugin.title_command(name):
        # A held rename survives a relaunch on the same conversation: our own last
        # title stays the echo, so the next tick retypes this name instead of taking
        # the tool's older title for the owner's rename. Once the new name takes it
        # stops being an echo, as without a relaunch.
        echo = before.get("session_title")
        if (conversation and before.get("conversation") == conversation
                and echo and echo != name):
            config.update_session(name, title_sync=None)
        else:
            config.update_session(name, session_title=name if plugin.title_facts["at_launch"] else None,
                                  title_sync=None)
    # launched under the name again: not the stopped one, and not the owner's closed one, and
    # running none of the background work the last one's screen showed (`watch.screen_holds`),
    # and sent back by nothing yet: whatever refused the last one's `continue` says nothing of it
    watch.seat_write(name, stopped_at=None, closed_by_owner=None,
                     usage_wait=None, usage_refusal=None, holds=None, stop_nudged=None)
    if failed:
        raise failed


# Seconds a restart keeps a pane's keys off at most: tmux gives them back itself, should ak die
# or stall past it, and unsets FROZEN_OPTION, so a respawn that late is refused.
FROZEN_MOST = 10
FROZEN_OPTION = "@ak_frozen"


class Kept(config.Error):
    """A harness `_start_harness`'s last look kept: nothing failed, unless a put-back raises."""


def running_harness(name, session=None):
    """The harness that seat runs now: the one in its pane, else its record's model's, both read afresh."""
    from . import watch   # here, not at the top: watch imports this module
    pid = session and not any(session.get(key) for key in CLOSED) and watch.pinned(session).get("pid")
    if harness := pid and pane_harness(pid):
        return harness
    with look.aside():
        return seat_harness(config.session_records().get(name) or {})


def side_chat_kept(name, pane="", session=None):
    """Why no restart ends that seat's program now, or "": a side chat is open in it, which nothing keeps.
    A server that does not say, of a chat or at all, holds none back unless `pane` draws one: silent for
    good, it would keep the seat."""
    from . import watch   # here, not at the top: watch imports this module
    harness = running_harness(name, session)
    if harness_plugin(harness).side_chat_open(config.session_records().get(name) or {}):
        return "close its side chat first, then wait a minute"
    return "close its side chat first" if harness and pane and watch.side_chat(harness, pane) else ""


def launch_pane(name, server):
    """The pane our launch created, even if another window is active; None once it is gone."""
    rc, pane = tmux_out("show-options", "-qv", "-t", f"={name}:", PANE_OPTION, socket=server)
    if rc == 0 and re.fullmatch(r"%[0-9]+", pane):
        rc, owner = tmux_out("display-message", "-p", "-t", pane, "#{session_name}",
                             socket=server)
        if rc == 0 and owner == name:
            return pane
    return None


def running_pane(name, server=None):
    """That seat's `launch_pane` while its harness runs in it, else None; on `server` where given,
    for a caller that goes on to read that pane: its id names another pane on another server."""
    server = seat_socket(find(name)) if server is None else server
    pane = launch_pane(name, server)
    ended = pane and tmux_out("display-message", "-p", "-t", pane, "#{pane_dead}", socket=server)
    return pane if ended == (0, "0") else None


def running_panes():
    """{session: its `running_pane`} of every session, in one ask a server; agentkit's own last,
    as its seat has a name both hold (`sessions`)."""
    panes, said = {}, f"#{{session_name}}\t#{{pane_id}}\t#{{{PANE_OPTION}}}\t#{{pane_dead}}"
    for server in ("", socket_name()):
        rc, out = tmux_out("list-panes", "-a", "-F", said, socket=server, utf8=True)
        rows = [line.split("\t") for line in out.splitlines()] if rc == 0 else []
        panes.update(dict.fromkeys(row[0] for row in rows))
        panes.update(row[:2] for row in rows if row[1:] == [*row[1:2] * 2, "0"])
    return panes


def harness_pane(name, server):
    """The pane our launch created (`launch_pane`); if it was removed, the session's current
    pane, as older launches used, by id: what is read there is what a respawn replaces,
    whichever window the owner selects meanwhile.  None where tmux names none."""
    pane = launch_pane(name, server)
    if pane:
        return pane
    rc, pane = tmux_out("display-message", "-p", "-t", f"={name}:", "#{pane_id}", socket=server)
    return pane if rc == 0 and re.fullmatch(r"%[0-9]+", pane) else None


def pane_folder(pane, server):
    """The folder that pane's process is in now, or None where tmux names none still there."""
    rc, out = tmux_out("display-message", "-p", "-t", pane, f"{PANE_PATH}\t.", socket=server,
                       utf8=True, errors="surrogateescape")
    folder = printed_path(out.partition("\t.")[0]) if rc == 0 else ""
    return Path(folder) if os.path.isabs(folder) and os.path.isdir(folder) else None


_TMUX_ESCAPES = {
    b"\\": b"\\", b'"': b'"', b"$": b"$",
    b"a": b"\x07", b"b": b"\x08", b"t": b"\x09", b"n": b"\x0a",
    b"v": b"\x0b", b"f": b"\x0c", b"r": b"\x0d",
}


def _tmux_unquote_bytes(text):
    """Undo tmux's `args_escape` quoting on `#{pane_start_command}`, as raw command bytes."""
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].encode("utf-8", "surrogateescape")
    if len(text) >= 2 and text[0] == text[-1] == '"':
        raw = text[1:-1].encode("utf-8", "surrogateescape")
        return re.sub(
            rb'\\([\\"$abtnvfr]|[0-3][0-7]{2})',
            lambda m: _TMUX_ESCAPES.get(m.group(1)) or bytes([int(m.group(1), 8)]),
            raw,
        )
    return text.encode("utf-8", "surrogateescape")


def _respawn_started(target, command, launch, had_launch, server):
    """Did `respawn-pane` already start a child in `target`, though a later command failed?

    The respawn list cannot carry an extra command before `@ak_input_tty` is cleared (that opens a
    hook window for the new wrapper to publish first, and eats tmux's 16 KiB argv budget).  A
    started launch file unlinks itself on exec; before it runs, tmux already holds a positive
    `pane_pid` (a refused fork leaves -1) and our exact `pane_start_command`.  Tagging a `utf8`
    query line and splitting only on `\\n` survives `after-display-message` hooks, `LC_ALL=C`,
    and Unicode line separators (`U+0085`, `U+2028`, `U+2029`) in the state path.
    """
    if had_launch and not launch.exists():
        return True
    tag = f"ak-check-{uuid.uuid4().hex}"
    _, out = tmux_out("display-message", "-p", "-t", target,
                      f"{tag} #{{pane_pid}} #{{pane_start_command}}",
                      socket=server, timeout=5, utf8=True)
    expected = os.fsencode(command)
    for line in out.split("\n"):
        if line.startswith(f"{tag} "):
            parts = line.split(" ", 2)
            if (len(parts) == 3 and parts[1].isdigit() and int(parts[1]) > 0
                    and _tmux_unquote_bytes(parts[2]) == expected):
                return True
            break
    return had_launch and not launch.exists()


def _start_harness(name, cwd, cmd, session, started=lambda: None, still=None,
                   unsent=lambda: None):
    """The harness in the seat: respawned in its pane -- the one `session` is bound to, as the
    one a caller read (`watch._pane`), else its harness's -- or a new session.  `started` is
    called once it runs, before the setup after it that can still fail.

    `still`, for a live harness replaced unasked, is asked of the pane once the respawn is
    ready, with that pane taking no keys until the new harness runs: what it saw is all the old
    one holds.  False leaves that harness as it is, and raises Kept.

    `unsent` is called where finding the pane, building its command or freezing it fails: no
    respawn was asked, so the old harness is as it was.  A respawn that fails may have started."""
    if session:
        try:
            server = seat_socket(session)
            target = session.get("pane") or harness_pane(name, server)
            if not target:
                raise config.Error(f"cannot resume the session {name}: tmux named no pane of it")
            values = seat_env(name, server)
            command, launch = seat_command(name, cmd, server)
            had_launch = launch.exists()
            thaw = ("set-option", "-pu", "-t", target, FROZEN_OPTION, ";",
                    "select-pane", "-e", "-t", target)
            if still:
                # Keys pressed from here on reach no harness, so none is lost in the old one's
                # composer as it is killed: dropped as on any restart, until the new one runs.
                # A previous move's timer can fire during this freeze. Let if-shell compare
                # its tag at expiry, past run-shell's own format expansion when scheduled.
                tag = secrets.token_hex(16)
                same = tmux_format_literal(f"#{{==:#{{{FROZEN_OPTION}}},{tag}}}")
                release = " ".join(w if w == ";" else shlex.quote(w) for w in thaw)
                frozen = tmux_out("set-option", "-p", "-t", target, FROZEN_OPTION, tag, ";",
                                  "select-pane", "-d", "-t", target, ";", "run-shell", "-b", "-d",
                                  str(FROZEN_MOST), "-C",
                                  f"if-shell -F -t {target} '{same}' {{ {release} }}",
                                  socket=server)[0] == 0
                if not (frozen and still(target)):
                    # Its answer goes unread: FROZEN_MOST's timer gives the keys back whatever it
                    # says, and a pane the owner closed, or a server gone with its last pane,
                    # answers as a refused thaw does: it cannot tell a fault from the owner's close.
                    tmux_out(*thaw, socket=server)
                    launch.unlink(missing_ok=True)
                    raise (Kept if frozen else config.Error)(
                        f"{name} changed as its harness was to be replaced; kept")
        except BaseException:
            unsent()
            raise
        # One command list: a failed respawn keeps the old tty, and a new wrapper's
        # publishing client cannot run before the old name is removed.  A frozen pane's list
        # stops at its first command once the freeze has run out: keys may have reached it.
        # In `cwd`, the folder `cmd` was built in: with no -c, tmux starts a pane whose own
        # folder is gone in HOME, which its command never named.
        rc, out = tmux_out(*(("show-options", "-pv", "-t", target, FROZEN_OPTION, ";")
                             if still else ()),
                           "respawn-pane", "-k", "-c", tmux_folder(cwd), "-t", target,
                           *pane_env(values), command,
                           ";", "set-option", "-pu", "-t", target, INPUT_TTY_OPTION,
                           *((";", *thaw) if still else ()), socket=server,
                           path_shim=True, timeout=5)
        if rc != 0:
            if still:
                tmux_out(*thaw, socket=server)
            if _respawn_started(target, command, launch, had_launch, server):
                live_sync.touch_seats_moved()
                started()
            else:
                launch.unlink(missing_ok=True)
            raise config.Error(f"cannot resume the session {name}: {out}")
        live_sync.touch_seats_moved()   # its pane runs again, held up by no setup after
        started()
        # A refused respawn leaves the old harness up: its menu keeps that same home too.
        seat_environment(name, server, values, then=[
            ["set-option", "-F", "-t", target, PANE_OPTION, "#{pane_id}"]])
        if on_own_server(session):
            from . import statusbar   # here, not at the top: the bar's module imports this one
            statusbar.dress(name)
    else:
        start(name, cwd, cmd, started)


def on_disk(path):
    """A file's bytes, b"" when it is gone, None when it cannot be read: compared as bytes, so
    one a failed write cut mid-character is only one to write again."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""
    except OSError:
        return None


def takes_prompt_context(record, conversation):
    """Only the seat's own conversation, on a harness whose prompt hook carries context."""
    return bool(record and seat_plugin(record).prompt_context and owns(record, conversation))


def rulebook_due(name):
    """(record, conversation, rulebook) when the seat's conversation is to be told its rulebook,
    else None; `name` is the name it goes by now.

    A fresh conversation, including one started with `/clear`, holds its launch's rules
    until handed newer ones. A Codex thread resumed at launch holds unknown rules and is
    due the whole rulebook, as is a seat launched before its rulebook digest was recorded."""
    record = config.session_records().get(name)
    conversation = seat_conversation(record) if record else None
    if not takes_prompt_context(record, conversation):
        return None
    holds = held_sha(record, conversation)
    text = config.seat_rulebook(name)
    return (record, conversation, text) if config.rulebook_digest(text) != holds else None


def held_sha(record, conversation):
    """The digest last handed to this conversation, else its launch's. A thread resumed at
    launch (`first_turn_rulebook`) holds unknown rules (None) until it is handed the rulebook,
    and so does one whose store says it compacted since (`rulebook_handed`)."""
    read = record.get("rulebook_read") or {}
    if read.get("conversation") != conversation:
        return record.get("rulebook_sha")
    sha = read.get("sha")
    return sha if read == rulebook_handed(record, conversation, sha) else None


def rulebook_handed(record, conversation, sha):
    """What the record keeps of rules handed to `conversation`: their digest, and how often it
    had compacted by then, where only its store says so (`Harness.compactions`)."""
    handed = {"conversation": conversation, "sha": sha}
    count = seat_plugin(record).compactions(conversation)
    return {**handed, "compactions": count} if count else handed


def rulebook_change(name, record, conversation, text):
    """What changed from the rulebook `conversation` holds to `text`, as a unified diff, or ""
    where ak no longer has the one it holds.  Any copy of it will do, under any name the seat
    had, since a rename leaves some behind: its `held` file, of the rules it was last handed;
    its `rules` file, of those a conversation said it read before prompts carried them; or its
    launch's."""
    holds = held_sha(record, conversation)
    for each in plan.names(name):
        for held in (config.seat_file("held", each), config.seat_file("rules", each),
                     config.rulebook_path(each)):
            data = on_disk(held)
            if data and config.rulebook_digest(data) == holds:
                return "".join(difflib.unified_diff(
                    data.decode(errors="replace").splitlines(True), text.splitlines(True),
                    "the rulebook you hold", "your current rulebook", n=1))
    return ""


def fetch_project(repo):
    """Bring `repo`'s `origin/HEAD` -- what `config.seat_rulebook` reads -- up to origin's default
    branch as it is now: every branch fetched, as a run fetches before cutting its base, whatever
    the clone's own refspec follows, then `origin/HEAD` pointed again at the branch origin calls
    default, created where the checkout has none and moved where origin changed it.  Only
    `repo`'s own repository (`gitcall.project_env`): a path whose `.git` is gone or is none
    fails. Return the environment used to read the same refs after the pass."""
    from . import run
    env = gitcall.project_env(repo)
    run.fetch(repo, "--quiet", *run.FETCH_ORIGIN_BRANCHES, check=True, env=env)
    run.git(repo, "remote", "set-head", "origin", "--auto", env=env)
    return env


def fetched(repo):
    """Whether `repo` has the ref its seats' rules are read from (`config.RULES_REF`):
    `fetch_project` made it, or a clone did."""
    from . import run
    return bool(run.git(repo, "rev-parse", "--verify", "--quiet", config.RULES_REF,
                        check=False, env=gitcall.project_env(repo)))


def write_rulebook(session, new=None):
    """Write the rulebook `session` is launched with (`config.seat_rulebook`, `new` the record a
    new seat is saved as once it opens) under its name and return its path:
    ~/.agentkit/state/rulebook-<session>.md, under $AGENTKIT_RULEBOOK_DIR instead for a dry run.

    A launch fetches no project that has been fetched: it reads the rules as last fetched,
    which is what every open seat has, and the tick's fetch brings a later merge to both, carried
    by the seat's next prompt.  Only a project nothing has fetched yet is fetched first, so its
    first seat opens with its rules.  A dry run fetches nothing.  A file that cannot be written
    refuses the launch: a session is opened with its rules or not at all.
    """
    path = config.rulebook_path(session)
    with look.one_look():     # the project it fetches is the one its rulebook reads
        repo = (config.session_records().get(session, {}) if new is None else new).get("repo")
        if os.environ.get(config.RULEBOOK_DIR_ENV):
            path = Path(os.environ[config.RULEBOOK_DIR_ENV]) / path.name
        elif repo and not fetched(Path(repo)):
            try:
                fetch_project(Path(repo))
            except config.Error:
                pass
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(config.seat_rulebook(session, new))
        except OSError as exc:
            raise config.Error(f"no rulebook for {session or 'this seat'}: {exc}") from exc
    return path


def _fetch_workers(group_count):
    """Concurrent fetch slots bounded by eligible groups and local CPU availability."""
    cpus = max(1, host.cpu_count() or 1)
    if hasattr(os, "sched_getaffinity"):
        with suppress(OSError):
            cpus = min(cpus, len(os.sched_getaffinity(0)) or 1)
    return 1 if group_count <= 1 or cpus <= 1 else min(group_count, max(2, math.isqrt(cpus)))


def _fetch_parallel(groups, workers, outcomes):
    """Run independent `groups` across up to `workers` threads; return repos to retry serially."""
    queue, lock, stop = deque(groups), threading.Lock(), threading.Event()
    retry, unexpected, threads = [], [], []

    def worker(done):
        try:
            while not stop.is_set():
                with lock:
                    if not queue or stop.is_set():
                        return
                    group = queue.popleft()
                for index, repo in enumerate(group):
                    if stop.is_set():
                        return
                    try:
                        result = fetch_project(repo)
                    except config.Error as exc:
                        result = str(exc)
                    except OSError:
                        # Shed concurrency on resource limits (e.g. EMFILE) and retry once descriptors clear.
                        with lock:
                            retry.extend(group[index:])
                        return
                    except BaseException as exc:
                        with lock:
                            unexpected.append(exc)
                        stop.set()
                        return
                    with lock:
                        outcomes[repo] = result
        finally:
            done.set()

    try:
        for _ in range(workers):
            done = threading.Event()
            thread = threading.Thread(target=worker, args=(done,))
            threads.append((thread, done))
            try:
                thread.start()
            except (OSError, RuntimeError):
                threads.pop()
                break
        for thread, _done in threads:
            thread.join()
    except BaseException:
        stop.set()
        # Wait on `done` before `join`: an interrupted Python 3.11 join can mark a live thread stopped.
        while True:
            try:
                for thread, done in threads:
                    if thread.ident is not None:
                        done.wait()
                        thread.join()
                break
            except KeyboardInterrupt:
                pass
        raise
    if unexpected:
        raise unexpected[0]
    return retry + [repo for group in queue for repo in group]


def fetch_projects(fetched=None, published=None):
    """The tick's pass: `fetch_project` for each checkout and each project a seat is filed under,
    each one fetched added to the set `fetched`.

    Only a fetch shows a merge there, ak's own or one made anywhere else; the seat's next prompt
    then carries the new rules (`rulebook_news`), and each project, with a seat or none, runs its
    new `setup:` (`machine_setup`).  Independent repositories overlap within a small CPU-based
    bound, while checkouts sharing a Git common directory stay in order and checkouts that cannot
    be grouped safely run without overlap.  A project that fails is named and waits for the next
    tick, after every other project is fetched.
    """
    from . import verification
    repos = sorted({*checkouts(), *(Path(record["repo"]) for record in
                                    config.session_records().values() if record.get("repo"))})
    outcomes, grouped = {}, {}

    def group_key(repo):
        try:
            info = os.stat(gitcall.common_dir(repo, env=gitcall.project_env(repo)))
        except (config.Error, OSError, ValueError):
            return None
        return (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None

    def serial(items):
        for repo in items:
            try:
                outcomes[repo] = fetch_project(repo)
            except config.Error as exc:
                outcomes[repo] = str(exc)

    def flush():
        if not grouped:
            return
        groups = list(grouped.values())
        grouped.clear()
        workers = _fetch_workers(len(groups))
        retry = (_fetch_parallel(groups, workers, outcomes) if workers > 1
                 else [repo for group in groups for repo in group])
        if retry:
            serial(sorted(retry))

    try:
        if _fetch_workers(len(repos)) <= 1:
            serial(repos)
        else:
            for repo in repos:
                key = group_key(repo)
                if key is None:
                    flush()
                    serial([repo])
                else:
                    grouped.setdefault(key, []).append(repo)
            flush()
    finally:
        successful = {repo: outcomes[repo] for repo in repos if isinstance(outcomes.get(repo), dict)}
        if fetched is not None:
            for repo in successful:
                fetched.add(repo)
    if verification.publish(successful) and published is not None:
        published.extend(repos)
    failed = [outcomes[repo] for repo in repos if repo not in successful]
    if failed:
        raise config.Error("; ".join(failed))


def replace_file(path, data):
    """Write `data` to `path` whole: a reader sees the old file or the new one, never half.

    Temp names keep `path.name` at the start so interrupted seat-state writes remain recognizable
    to `gc.stale_seat_files`, falling back to a shorter prefix only when `path.name` leaves no
    room within NAME_MAX.  Files are always published 0600 so an unusual umask never leaves an
    unreadable state file behind.
    """
    path = Path(path)
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    except OSError as exc:
        if exc.errno != errno.ENAMETOOLONG:
            raise
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name[:16]}.", suffix=".tmp")
    try:
        try:
            handle = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def rulebook_news(session, conversation, whole=lambda news: news):
    """What a seat's next prompt carries when its conversation is to be told its rulebook: "".

    A harness reads its rulebook only when it opens, so a seat left open across a change to
    `orchestrator.md`, this host's `rules.md`, the numbers it sets or its project's `AGENTS.md`
    -- a merge, or the seat filed elsewhere -- would keep working to the old rules.  Reopening it
    replaces its pane, and nothing on a screen proves the owner has no draft there, so the
    seat is told instead, with the prompt that starts its next turn: what changed since the
    rulebook it holds (`rulebook_change`), or the whole rulebook where ak no longer has that one.
    Only its own conversation is told (`owns`): a client started inside the seat inherits its
    name and is never it.  Handing it over records it as held, so later prompts carry nothing
    until the rules change again; a prompt the harness drops after this loses the change until
    a compaction or `/clear` tells it again from the launch's rulebook.  Where the record
    cannot be written nothing is handed over, and the next prompt tries again.  News that would
    make the prompt's whole context (`whole`) too long for its harness goes to a file the
    prompt names instead, until the code there comes back (`rulebook_pointer`).  No seat's
    lock: a delivery holds it while it types this very prompt, and the record's own lock
    refuses a write over a rename.  A harness whose prompt hook carries no context (`context`
    on its `UserPromptSubmit` event) reads the new rulebook at its next launch.
    """
    name = config.resolve_session(session)
    found = rulebook_due(name)
    if not found or found[1] != conversation:
        return ""
    record, _, text = found
    sha = config.rulebook_digest(text)
    handed = rulebook_handed(record, conversation, sha)
    told = record.get("rulebook_told") or {}
    pending = told == {**handed, "code": told.get("code")}
    change = rulebook_change(name, record, conversation, text)
    if change:
        # what changed, not the whole rulebook again: most changes are a line or two
        news = ("Your rulebook changed: the diff below takes the one you hold to your current "
                "one, and where your current rulebook differs from the one you were opened "
                f"with, it wins.\n\n{change}")
    else:
        news = ("Your current rulebook follows, whole: where it differs from the one you were "
                f"opened with, it wins.\n\n{text}")

    def fits(part):
        return seat_plugin(record).context_fits(whole(part))

    if pending or not fits(news):
        return rulebook_pointer(name, told if pending else None, handed, news, fits)
    try:
        if config.update_session(name, rulebook_read=handed) is None:
            return ""
    except OSError:
        return ""
    try:
        replace_file(config.seat_file("held", name), text.encode())   # what a later change is told against
    except OSError:
        pass        # a change is then told whole
    return news


def rulebook_pointer(name, told, handed, news, fits):
    """What a prompt carries in place of `news` too long for it, or for a prompt before it: the
    seat's `change` file, which holds `news` and ends with `ak orch rules CODE`.  Only that file
    gives the code, so running it says the conversation read the file to its end
    (`rulebook_ack`), and until then nothing is held: every prompt names the file again, however
    short its other context, with the code `told` recorded while the rules stay the same.  A
    prompt whose other context leaves no room even for this (`fits`) names nothing, since more
    would cut that context off, and neither does one whose record or file cannot be written:
    the next prompt tries again."""
    path = config.seat_file("change", name)
    # as short as its two instructions allow: it gives way only where nothing naming the file fits
    pointer = f"Read all of {path}; run its last line."
    if not fits(pointer):
        return ""
    try:
        if not told:
            told = {**handed, "code": secrets.token_hex(6)}
            if config.update_session(name, rulebook_told=told) is None:
                return ""
        replace_file(path, (f"{news.rstrip()}\n\nOnce you have read all of the above, run this "
                            f"to say so:\n\nak orch rules {told['code']}\n").encode())
    except OSError:
        return ""
    return pointer


def prompt_news(session, conversation, said=None, records=None):
    """Rulebook news, run endings, open questions and files the owner pasted.

    `said` is None for harness bookkeeping; the hook extracts the owner's words once for
    both this foreground context and its background answer.  Endings ride only on words
    (`handback.riding`), found in `records` where the caller has read the runs: one that rode
    is told for good, and a slash command may start no turn to read it in.
    """
    from . import handback, macbridge, notify
    name = config.resolve_session(session)
    record = config.session_records().get(name)
    besides = []

    def context(news):
        return "\n\n".join(filter(None, (news, *besides)))

    if said is not None and takes_prompt_context(record, conversation):
        besides += notify.answer_context(name, said), macbridge.pasted_context(said)
        # told for good, so after those, and only as many as fit beside them
        besides.insert(0, handback.riding(
            name, records, lambda told: seat_plugin(record).context_fits(context(told))))
    # the rulebook last: held from its hand-over on, so nothing may fail after it
    with suppress(Exception):       # rules ak cannot read: the rest is said all the same
        return context(rulebook_news(session, conversation, context))
    return context("")


def rulebook_compacted(session, conversation):
    """A compaction keeps the launch's rulebook, which is in the system prompt, and drops what
    the conversation read since, so it holds its launch's again: its next prompt tells it what
    changed since then (`rulebook_news`), never a change from rules it was handed since.
    Without the seat's lock: a hand-over landing between the read and the write only means it
    is told once more."""
    current = config.resolve_session(session)
    if owns(config.session_records().get(current) or {}, conversation):
        config.update_session(current, rulebook_read=None, rulebook_told=None)


def rulebook_ack(name, code):
    """The seat's conversation read the rulebook file its prompt named (`ak orch rules CODE`):
    its prompts stop naming it until the rules change again.  The code is the one that file
    ended with, for that conversation and those rules (`rulebook_pointer`), so a client that
    inherited the seat's name, and rules that changed since, say nothing read."""
    from . import notify
    with notify.session_lock(name) as current:
        record = config.session_records().get(current) or {}
        told = record.get("rulebook_told") or {}
        if not code or told.get("code") != code:
            raise config.Error("that is not the code the seat's latest prompt gave; read the "
                               "rulebook that prompt names and run the code it gives")
        if not owns(record, told.get("conversation")):
            raise config.Error(f"{current}'s conversation is not the one that code was given to")
        text = config.seat_rulebook(current)
        if told.get("sha") != config.rulebook_digest(text):
            raise config.Error("the rules changed since that prompt; the next one names them")
        try:
            replace_file(config.seat_file("held", current), text.encode())   # what a later change is told against
        except OSError:
            pass        # a change is then told whole, as before
        config.update_session(current, rulebook_told=None, rulebook_read={
            key: value for key, value in told.items() if key != "code"})


def cmd_rules(argv):
    if len(argv) != 1:
        raise config.Error("usage: ak orch rules CODE")
    # the name the seat was launched under: its rulebook file is under it, as its hook reads it
    name = os.environ.get(config.SESSION_ENV)
    if not name:
        raise config.Error("ak orch rules belongs to a seat; run it inside one")
    rulebook_ack(name, argv[0].strip())
    print("rulebook read")
    return 0


def cmd_pair(argv):
    if len(argv) != 1:
        raise config.Error("usage: ak orch pair SEAT")
    if not config.remote_control(config.load()):
        raise config.Error(f"Remote Control is off in ~/.agentkit/{config.CONFIG_NAME} "
                           "(remote_control = false)")
    # the seat's tool answers: its words and exit status are the verb's own
    return subprocess.run([sys.executable, str(config.REPO / "tools/codex-seat.py"),
                           "--pair", argv[0]]).returncode


def owns(record, conversation):
    """That conversation is the seat's own: the one its harness says it holds, on evidence the
    harness vouches for -- a launcher-issued id, or its own -- never a guess or a client that
    inherited the seat's name."""
    return bool(conversation) and seat_conversation(record) == conversation and resumable(record)


STAMP_KEYS = ("seen", "exited_since")   # the record keys `stamp` writes to date a sighting


def stamp():
    """Start an exit-retention clock once; dead panes must not keep winding `seen`."""
    now = int(time.time())
    found = {s["name"]: s for s in sessions()}
    for name, record in records().items():
        seat = found.get(name)
        if seat and (not seat.get("exited") or seat.get("attached")):
            if (record.get("exited_since") or type(record.get("seen")) not in (int, float)
                    or now - record["seen"] > SEEN_EVERY):
                config.update_session(name, seen=now, exited_since=None)
        elif seat and not record.get("exited_since"):
            config.update_session(name, exited_since=now)
        elif not seat and not record.get("seen"):
            config.update_session(name, seen=now)


def retire_exited(name):
    """tmux itself rechecks dead/attached/owned in the command that removes the seat.

    Only a single dead pane is automatically retired. An unfamiliar multi-pane layout, an
    unknown option, a legacy server or a failed probe can never authorize a kill.
    """
    rc, value = tmux_out("display-message", "-p", "-t", f"={name}:",
                         "#{session_id} #{pane_id} #{pane_dead_time}")
    parts = value.split()
    if rc or len(parts) != 3 or not re.fullmatch(r"\$[0-9]+ %[0-9]+ [0-9]+", value):
        return False
    sid, pane, died = parts
    if time.time() - int(died) < config.SESSION_STALE:
        return False                    # a respawn may have exited since the previous stamp
    conditions = ["#{pane_dead}", "#{==:#{session_attached},0}", "#{==:#{session_windows},1}",
                  "#{==:#{window_panes},1}", "#{==:#{@ak_orch},1}",
                  f"#{{==:#{{session_id}},{sid}}}", f"#{{==:#{{pane_id}},{pane}}}",
                  f"#{{==:#{{pane_dead_time}},{died}}}"]
    condition = conditions[0]
    for term in conditions[1:]:
        condition = "#{&&:" + condition + "," + term + "}"
    rc, _ = tmux_out("if-shell", "-F", "-t", f"={name}:", condition,
                     f"kill-session -t {shlex.quote('=' + name)}")
    return rc == 0 and session_absent(name)


def session_absent(name):
    """A failed tmux probe is not proof of absence (permissions and transport can fail too)."""
    rc, out = tmux_out("has-session", "-t", f"={name}")
    return rc == 1 and ("can't find session:" in out or no_server(out))


def no_server(said):
    """Whether tmux's refusal says no server listens on its socket."""
    return "no server running on" in said or (
        "error connecting to" in said and "(No such file or directory)" in said)


def seatless(name):
    """No seat holds that name, on tmux's own word: no session by it, or one that is no seat
    (`seated`).

    Asked of that one session afresh, and never taken from a listing a failed probe left empty.
    """
    if find(name) is not None:
        return False
    rc, out = tmux_out("display-message", "-p", "-t", f"={name}:", f"#{{session_id}}\t#{{{MARK}}}")
    if rc != 0:
        return session_absent(name)
    sid, _, mark = out.partition("\t")
    return name not in seated(None, {name: (sid, mark)})


def needs_owner(name):
    """Whether that seat's row and record stand for the owner though nothing else keeps them: a
    question of its own unread, or a reopening that failed (`watch.revive_seats`)."""
    from . import watch   # here, not at the top: watch imports this module
    if watch.seat_read(name).get("unopened"):
        return True
    path = config.notify_path(name)
    if not retention.present(path):
        return False
    # Seat maintenance is allowed to read normally, including on macOS and linked homes.
    # GC's strict no-atime reader must not turn every ordinary notice into an unread question.
    try:
        notice = config._read_json(path, shared=True)
    except config.Error:
        return True                   # an unreadable notice might still need an answer
    return not isinstance(notice, dict) or (notice.get("kind") == "needs" and not notice.get("seen"))


def forgotten(tag, found):
    """ak holds nothing of the seat a side session's tag names: no record or rename pointer and
    no session in tmux, under the tag or where its renames lead.  Asked afresh each time, as a
    seat may open under the name while the session's screens are saved or its processes end.
    A record it cannot read, a rename chain it cannot follow or a failed tmux probe is no proof
    the seat is gone.  `found` names the seats tmux holds (`sessions`)."""
    try:
        names = {tag, config.resolve_session(tag)}
    except (config.Error, OSError):
        return False
    if not names.isdisjoint(found) or any(retention.present(config.session_path(name))
                                          for name in names):
        return False
    # By name as tmux lists it: a target reads `$1` as an id.  An exited server holds none; a
    # probe that fails otherwise is no proof.
    rc, out = tmux_out("list-sessions", "-F", "#{session_name}")
    return names.isdisjoint(out.splitlines()) if rc == 0 else rc == 1 and no_server(out)


def sweep_finished(found, log):
    """Save and close a seat's auxiliary sessions after every pane has been dead for a day, or
    at once, live panes and all, when ak has forgotten the seat: nothing else ever ends them."""
    rc, out = tmux_out("list-panes", "-a", "-F",
                       f"#{{session_id}}\t#{{session_name}}\t"
                       f"#{{{MARK}}}\t#{{pane_id}}\t#{{pane_dead}}\t#{{pane_dead_time}}\t.")
    if rc:
        return
    grouped = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 7 or not re.fullmatch(r"\$[0-9]+", parts[0]):
            return                      # an incomplete snapshot cannot prove all panes dead
        grouped.setdefault(parts[0], []).append(parts[1:-1])
    # A format can inherit the server's tag. Use it only to leave a recent session
    # alone, never to retire one. A busy seat may have hundreds of these in a day.
    of_open_seats = set()
    if found and len(grouped) > len(found):
        rc, hints = tmux_out("list-sessions", "-F", f"#{{session_id}} #{{{guard.TMUX_OWNER}}}")
        if not rc:
            of_open_seats = {sid for sid, _, tag in (line.partition(" ") for line in hints.splitlines())
                             if tag in found}
    cutoff = time.time() - 86400
    for sid, panes in grouped.items():
        name, mark = panes[0][:2]
        if (mark == "1" or name in found or guard.seat(name)
                or any(not re.fullmatch(r"%[0-9]+", p[2]) for p in panes)):
            continue
        finished = all(p[3] == "1" and p[4].isdigit() and 0 < int(p[4]) <= cutoff
                       for p in panes)
        if not finished and sid in of_open_seats:
            continue
        # The session's own environment: a format's #{} falls back to the server's, which holds
        # the tag whenever a process in a tagged pane started this server.
        rc, tag = tmux_out("show-environment", "-t", sid, guard.TMUX_OWNER)
        owner = tag.removeprefix(f"{guard.TMUX_OWNER}=")
        if rc or owner in (tag, "") or not (finished or forgotten(owner, found)):
            continue
        try:
            config.TMP.mkdir(parents=True, exist_ok=True)
            # Hold the directory itself: neither an existing file nor a linked tmp directory
            # can redirect the screen save, even if its pathname changes while we capture.
            directory = os.open(config.TMP, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                filename = f"tmux-{uuid.uuid4().hex}.txt"
                fd = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=directory)
                with os.fdopen(fd, "w", encoding="utf-8") as screen:
                    screen.write(f"{name} (started by {owner})\n")
                    for pane in panes:
                        screen.write(f"{pane[2]}\n")
                        screen.flush()
                        captured = subprocess.run(tmux_argv(socket_name(), "capture-pane", "-p",
                                                           "-t", pane[2]), stdout=screen,
                                                  stderr=subprocess.PIPE, env=tmux_env(), timeout=5)
                        if captured.returncode:
                            raise OSError(f"could not capture {pane[2]}")
            finally:
                os.close(directory)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log(f"WARN could not save the side session {name}: {exc}")
            continue
        # Recheck every window and pane inside tmux's kill command: a pane respawned, added
        # or moved during capture must survive, as must a session renamed into a seat or whose
        # own tag was cleared or changed. #{} reads the session's value while it holds one;
        # once it holds none, show-environment fails and tmux skips the rest of the list.
        snapshot = f"{owner}/{name}/" + "".join(f"{p[2]}/{p[3]}/{p[4]};" for p in panes)
        snapshot = snapshot.replace("#", "##").replace(",", "#,").replace("}", "#}")
        condition = (f"#{{&&:#{{!=:#{{{MARK}}},1}},"
                     f"#{{==:#{{{guard.TMUX_OWNER}}}/#{{session_name}}/"
                     f"#{{W:#{{P:#{{pane_id}}/#{{pane_dead}}/#{{pane_dead_time}};}}}},"
                     f"{snapshot}}}}}")
        # A seat opened under the owner's name during capture takes its sessions back.
        if not guard.seat(name) and (finished or forgotten(owner, found)):
            tmux_out("show-environment", "-t", sid, guard.TMUX_OWNER, ";",
                     "if-shell", "-F", "-t", sid, condition, f"kill-session -t '{sid}'")
            if session_absent(sid):     # tmux reads `=$1` as session $1, renamed or not
                log(f"closed {name}, a side session {owner} started; its screens are in "
                    f"{config.TMP / filename}")


def sweep(log):
    """Retire old detached dead seats and stale records; preserve active job evidence.

    A record's week runs from the seat's last sighting in tmux, or from the owner's stop where
    there was one (`watch.seat_stopped_at`): a seat long gone from tmux that the owner stops
    today keeps its row and its number the whole week.  One an older ak put to sleep is kept
    until the tick reopens it (`watch.slept`).
    """
    from . import handback, job as jobs, watch   # here, not at the top: all import this module
    found = {s["name"]: s for s in sessions()}
    sweep_finished(found, log)
    protected = {name for name, seat in found.items()
                 if seat.get("legacy") or not seat.get("exited") or seat.get("attached")}
    for directory, state in run_record.sweep_records():
        try:
            if not transitions.unfinished(state):
                if not handback.undelivered(state):
                    continue
                # Deciding how to deliver one ending can read every run again.
                owner = transitions.launched_session(state)
                if not owner or owner in protected or watch.seat_closed_by_owner(owner):
                    continue
                if not watch.unheard(((directory, state),)):
                    continue
            protected.add(transitions.launched_session(state))
        except (config.Error, TypeError, ValueError, AttributeError) as exc:
            log(f"WARN cannot identify the owner of {directory.name}: {exc}")
    protected.update(name for name in jobs.pending_handbacks()
                     if not watch.seat_closed_by_owner(name))
    now = time.time()
    for name, record in records().items():
        seat = found.get(name)
        since = (record.get("exited_since") if seat
                 else watch.seat_stopped_at(name) or record.get("seen"))
        if (name in protected or needs_owner(name) or watch.slept(name)
                or not retention.expired(since, now, config.SESSION_STALE)):
            continue
        # Resolve the configured directory, not the record itself: linked home directories
        # are supported, while linked/foreign/hard-linked record files remain ineligible.
        configured = config.session_path(name)
        path = configured.parent.resolve() / configured.name
        if not retention.safe(path) or path.with_suffix(".tmp").exists():
            continue
        if not seat and not session_absent(name):
            continue
        if seat and not retire_exited(name):
            continue
        log(f"forgot the session {name}, {'exited' if seat else 'gone'} for {age(since)}")
        forget_seat(name, record, log)


def forget_seat(name, record, log=lambda _: None):
    """Take a seat that is already gone off the host: its record, every state file of its own
    but its locks and its card, what its harness held for it, and the pointers a rename left.

    The second half of ending a seat, and the only thing that frees its name: `cmd_stop` on a
    seat already stopped, and `sweep`.  No typing lock: nothing is typed into a seat with no
    pane.  The lock files stay for the inodes writers hold or wait on.  Only the stop mark
    comes back into the seat file, where there was one: a hand-back of the seat's runs reads it
    and waits (`watch.seat_closed_by_owner`), nothing else of the seat's live state is left for
    a seat opened under the name, and the collector takes the mark a day later
    (`gc.stale_seat_files`).  The card is closed here where Discord takes the edit, and is the
    tick's to close where it does not.
    """
    from . import notify, watch
    closed = watch.seat_read(name)
    for path in session_owned_files(name):
        if path == config.card_path(name) or path.suffix in config.SEAT_LOCK_SUFFIXES:
            continue
        if not retention.safe(path.parent.resolve() / path.name):
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            log(f"WARN could not remove {path.name}: {exc}")
    live_sync.touch_seats_moved()   # its record gone: its row leaves every screen
    if closed.get("closed_by_owner"):
        watch.seat_write(name, stopped_at=closed.get("stopped_at"), closed_by_owner=True)
    notify.forget_card(name, log)     # its questions on Discord closed, not left standing
    seat_plugin(record).forget(record)
    drop_aliases(name)


# --- background jobs, on a server of their own -------------------------------


def job_running(name):
    """Is that background job up?  They live on the jobs server, invisible to the menu."""
    return tmux_out("has-session", "-t", f"={name}", socket=jobs_socket())[0] == 0


def job_env():
    """The `-e` pairs a job is started with: this process's environment, not the server's.

    A session tmux creates inherits whatever environment the command that started that server
    happened to carry, which for a server-of-jobs is nobody's idea of a promise.  What a job
    needs is handed over by name instead.  $AGENTKIT_SESSION is not one of them: a job speaks
    for no seat, and a seat's tag, which a server from before ak dropped it may hold, is blanked.
    """
    keep = [key for key in ("HOME", "PATH", "SHELL", "USER", "LANG", "TERM", "TMUX_TMPDIR")
            if os.environ.get(key)]
    keep += [key for key in sorted(os.environ)
             if key.startswith("AGENTKIT_") and key not in (config.SESSION_ENV,
                                                            config.RUN_DIR_ENV)]
    pairs = [f"{key}={os.environ[key]}" for key in dict.fromkeys(keep)] + [f"{guard.TMUX_OWNER}="]
    return [arg for pair in pairs for arg in ("-e", pair)]


def start_update():
    """Start `ak update` detached on the jobs server, and say so in one line.

    Never in the menu's own process: an update runs the whole acceptance gate, and the phone
    that started it would take it down with the connection the moment its app is closed.  What
    it comes to is left in a file the menu reads once, so the answer arrives even though the
    question came back empty-handed.
    """
    if job_running(UPDATE_JOB):
        return "update is already running; the result will show here when it is done"
    config.ensure_dirs()
    log = config.TMP / f"update-job-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex}.log"
    path = config.STATE / UPDATE_RESULT
    result, half, ok = (shlex.quote(str(path)), shlex.quote(str(path) + ".part"),
                        shlex.quote(str(log)))
    ak = shlex.join([sys.executable, str(config.REPO / "bin" / "ak"), "update"])
    # written aside and moved into place, because the menu takes that file the moment it is
    # there: an empty one, read and deleted while the update was still running, would be the
    # whole answer the user ever got
    owner = shlex.join([sys.executable, "-m", "agentkit.retention"])
    register = f"PYTHONPATH={shlex.quote(str(config.REPO))} {owner}"
    script = (f"(set -C; : >{ok}) || exit 1; "
              f"{register} begin {ok} update $$ || :; "
              f"trap {shlex.quote(f'{register} finish {ok} || :')} EXIT; "
              f"if {ak} >{ok} 2>&1; then printf 'update: done (%s)\\n' {ok}; "
              f"else printf 'update: FAILED (%s)\\n' {ok}; fi >{half}; mv {half} {result}")
    running = tmux_out("list-sessions", socket=jobs_socket())[0] == 0
    rc, out = tmux_out("new-session", "-d", "-s", UPDATE_JOB, *job_env(), "sh", "-c", script,
                       socket=jobs_socket(),
                       unit=None if running else f"agentkit-job-{UPDATE_JOB}")
    if rc != 0:
        raise config.Error(f"could not start the update: {out}")
    return "update started; result will show here"


def job_notices():
    """What a finished background job left for the menu: shown once, then forgotten."""
    path = config.STATE / UPDATE_RESULT
    try:
        text = path.read_text(encoding="utf-8")
        path.unlink(missing_ok=True)
    except (OSError, ValueError):
        text = ""
    try:
        with open(config.STATE / NOTICES, "r+", encoding="utf-8") as notices:
            fcntl.flock(notices, fcntl.LOCK_EX)    # a line being left is taken whole, or after
            text += notices.read()
            notices.truncate(0)
    except (OSError, ValueError):
        pass
    return [line.strip() for line in text.splitlines() if line.strip()]


def leave_notice(line):
    """Leave the next menu `line` to show once (`job_notices`)."""
    config.ensure_dirs()
    with open(config.STATE / NOTICES, "a", encoding="utf-8") as notices:
        fcntl.flock(notices, fcntl.LOCK_EX)        # held until the line is written, at close
        notices.write(line + "\n")


def rename(old, new, log=print, *, auto=False):
    """Give a running seat a new name, and move everything that carries it.

    tmux, the record, and every state file -- notify, seat, hook, plan, card and stop --
    all move, and every run the seat launched answers to the new name in its
    record; a pointer stays behind at the old name, because the orchestrator inside was
    started with the old name in its environment and hands it to every `ak` it runs --
    see config.resolve_session.  The bar is rewritten at once, so it never shows the old
    name until a tick.  With `auto`, return None if somebody has already named the seat.
    """
    new = session_name(new)
    from . import notify, watch
    with watch.state_lock(), ExitStack() as moved, ExitStack() as locks:
        old, record = config.followed_session(old)
        session = find(old)
        if not session:
            known = ", ".join(s["name"] for s in sessions()) or "none"
            raise config.Error(f"no orchestrator session {old!r} (running: {known})")
        if auto and not (record or {}).get("unnamed"):
            return None
        if new == old:
            config.update_session(old, unnamed=None)
            return new
        target, _ = config.followed_session(new)
        if new in (held_names() if target == old else taken_names()):
            raise config.Error(f"the name {new!r} is already spoken for")
        locks.enter_context(notify.session_lock(old))
        # An old name of this seat follows its pointer to the lock we already hold, until its
        # record moves back there: then a writer reaching it takes that name's own lock.
        locks.enter_context(notify.session_lock(new) if target != old else notify.name_lock(new))
        locks.enter_context(claims())    # no seat claims a conversation under the old name
        # A legacy seat stays on its own server when renamed.
        server = seat_socket(session)
        rc, out = tmux_out("rename-session", "-t", f"={old}", new, socket=server)
        if rc != 0:
            raise config.Error(f"tmux could not rename {old} to {new}: {out}")
        # marked once its records moved too, before any bar is told, or as a failure unwinds
        moved.callback(live_sync.touch_seats_moved)
        # A window inheriting the new name before its record exists launches as seatless.
        def publish():
            tmux_out("set-environment", "-t", new, config.SESSION_ENV, new, socket=server)
        config.rename_session(old, new, publish=publish)
        record = watch.title_record(new)
        pending = record.get("title_sync") or {}
        echoes = set(record.get("title_superseded", [])) - {new}
        if pending.get("tries") and pending.get("name") != new:
            # Its line can be sent or recorded later, after a newer title is confirmed.
            echoes.add(pending["name"])
        config.update_session(new, unnamed=None, title_superseded=sorted(echoes) or None,
                              title_conversation=record.get("conversation"))
        state = watch.load_state()
        if old in state["stalls"]:
            state["stalls"][new] = state["stalls"].pop(old)
        # Tombstone both generations so an in-flight tick cannot restore the old key or
        # overwrite the moved stop latch. The notice carries its open/progress facts itself.
        stamp = max(time.time(), math.nextafter(max(state["seen_at"].values(), default=0), math.inf))
        state["seen_at"].update({old: stamp, new: stamp})
        watch._write_state(state)
        # Keep the lifecycle lock until the old name is off the receipts. A run can
        # need the send lock to report its ending while it holds its receipt.
        locks.close()
        for run_dir in run_record.run_dirs():
            try:
                record = run_record.read_state(run_dir)
            except (config.Error, OSError, ValueError):
                continue
            # a first look without the lock, so a run the seat never launched is left as it is
            if not isinstance(record, dict) or old not in (record.get("launched_session"),
                                                           record.get("session")):
                continue
            try:
                with run_record.record(run_dir) as record:
                    for key in ("launched_session", "session"):
                        if record.get(key) == old:
                            record[key] = new
            except (config.Error, OSError, ValueError):
                pass
        moved.close()
        moved_seat = find(new)
        if moved_seat is not None and on_own_server(moved_seat):
            try:
                watch.announce_state(moved_seat)
            except (config.Error, OSError, ValueError):
                pass
            from . import statusbar   # here, not at the top: its module imports this one
            statusbar.retell(moved_seat)   # every other bar names it by its new name
    if moved_seat is not None:
        try:
            watch.sync_title(moved_seat, log)
        except (config.Error, OSError, ValueError) as exc:
            log(f"WARN {new}: title sync waits for a later tick: {exc}")
    return new


# --- the commands -----------------------------------------------------------


def state_word(session, cfg=None, records=None):
    """What the listing calls a seat: working, needs you, done, idle, out of usage or paused,
    and nothing else.

    One function decides it -- `watch.session_state` -- so the list, the menu,
    the status bar and the window title can never say different words about the same seat.
    A listing reads the seat's own screen first, as it always did, and publishes the answer
    to that seat's bar; it writes no word of its own.  `records` are the listing's one pass
    over the run records, read here where left out.
    """
    from . import watch   # here, not at the top: watch imports this module
    return watch.announce_state(session, cfg=cfg, look=True, records=records)["word"]


def _announce_observed(session, cfg=None, records=None):
    """One normal announcement and the inputs its explanation reads: (seat, decision, live)."""
    from . import watch   # here, not at the top: watch imports this module
    observed = {}
    found = watch.announce_state(session, cfg=cfg, look=True, records=records, observed=observed)
    return observed.get("session", session), found, observed.get("live") or {}


def _explain_lines(session, found, live):
    """Format `--why` lines from one announcement's effective seat, decision and observation."""
    lines = [f"{session['name']}  {found['word']}"]
    lines.append(f"  reason:    {found['reason'] or '-'}")
    if any(session.get(key) for key in CLOSED):
        lines.append("  authority: -     the process is gone; nothing here read its screen")
        return lines
    since = found.get("since")
    when = (time.strftime("%Y-%m-%d %H:%M", time.localtime(since)) + f" ({age(since)} ago)"
            if isinstance(since, (int, float)) else "unknown")
    lines.append(f"  authority: {live.get('authority') or 'default'}"
                 f"  rule: {live.get('rule') or '-'}")
    lines.append(f"  evidence:  {live.get('evidence') or 'nothing on the screen said otherwise'}")
    lines.append(f"  since:     {when}")
    return lines


def explain(session, cfg, records=None):
    """The `--why` block for one seat: its word, why it has it, on what, and since when.

    The word is one of the six every screen says; the evidence lines under it are the facts
    behind it.  A seat whose process is gone was never classified, and saying so is the honest
    answer rather than inventing a rule that matched.
    """
    return _explain_lines(*_announce_observed(session, cfg, records))


def cmd_why(argv):
    """`ak orch why NAME`: the same explanation, for one seat."""
    if command_help.show("orch why", argv):
        return 0
    if len(argv) != 1:
        raise config.Error("usage: ak orch why NAME")
    name = config.resolve_session(config.typed_session(argv[0]))
    session = next((s for s in listing() if s["name"] == name), None)
    if session is None:
        raise config.Error(f"no orchestrator session {argv[0]!r}; `ak orch list` shows them")
    print("\n".join(explain(session, config.load())))
    # Where there is no manager the seat's tmux server was started the way it always was, and
    # this is the one place that says so.
    plainly = "" if user_manager() else "; this seat's tmux server was started plainly"
    print(f"  slice:     {slice_line()}{plainly}")
    return 0


LIST_HEADERS = ["name", "project", "state", "tally", "orchestrator", "workers", "age"]


def _wrap_workers(workers, room):
    """One seat's worker list in whole names: wrapped at commas where the room
    runs out, never cut mid-name.

    A continued chunk keeps its trailing comma, so the pieces rejoin to the
    list; the last chunk stays bare. The comma is budgeted a cell, so a
    continued chunk still fits the room.
    """
    if terminal.cells(workers) <= room:
        return [workers]
    names, current, chunks = workers.split(","), "", []
    for name in names:
        added = name if not current else current + "," + name
        if current and terminal.cells(added + ",") > room:
            # the comma is budgeted, so a continued chunk still fits; only a
            # first name already filling the room keeps no comma to keep
            chunks.append(current + "," if terminal.cells(current) < room else current)
            current = name
        else:
            current = added
    if current:
        chunks.append(current)
    return chunks or [""]


def _narrow_table(rows, texts, notes, natural, width, gutter):
    """One seat's lines on a narrow screen: name and project first, then the
    state with its tally, the orchestrator with its age, then the workers.

    The project wraps whole onto a continuation, the tail splits across two
    lines, and each worker chunk keeps whole names: at phone widths every line
    stays within the width with nothing cut, and only a word longer than the
    screen itself is ever split.
    """
    name_room = natural[0]
    first_room = max(1, width - name_room - gutter)
    header = terminal.table_row(LIST_HEADERS[:2], [name_room, first_room], "", ["dim"] * 2)
    groups = []
    for row, text in zip(rows, texts):
        headed = terminal.title_lines(row[1], first_room)
        group = [terminal.table_row([row[0], headed[0]], [name_room, first_room])]
        for extra in headed[1:]:
            group.append(" " * (name_room + gutter) + extra)
        tail = [text, row[3], row[4], row[6]]
        if terminal.cells("  " + "  ".join(tail)) <= width:
            group.append(("  " + "  ".join(tail)).rstrip())
        else:
            group.append(("  " + "  ".join(tail[:2])).rstrip())
            group.extend("  " + line for line in
                         terminal.wrap("  ".join(tail[2:]), width - gutter, spaced=True))
        room = max(1, width - gutter)
        group.extend("  " + chunk for chunk in _wrap_workers(row[5], room))
        if notes.get(row[0]):
            group.append("  " + notes[row[0]])
        groups.append(group)
    return header, groups


def list_table(found, cfg, tallies, width, selections=None, records=None, words=None):
    """The seats table: the same design as `ak run status`.

    Fixed columns with two-space gutters, sized once from the rows on screen:
    name, project, state (glyph and word from terminal.STATES), tally,
    orchestrator, workers (all of them, wrapped onto a continuation under the
    workers column if they do not fit, never cut), age. The checkout path
    shows only with `--why`. On a
    screen too narrow for the seven columns the header names the seat and its
    project, and the state, tally, orchestrator, age and workers ride their own
    lines under it, every name whole. `selections` carries the seat records and
    `records` the run records the caller already loaded, so each is read once per listing;
    `words`, where given, are the rows' already-announced state words in `found`'s order.
    """
    from . import menu   # here, not at the top: menu imports this module
    if not found:
        widths = [terminal.cells(head) for head in LIST_HEADERS]
        return terminal.table_row(LIST_HEADERS, widths, "", ["dim"] * 7), []
    rows, notes = [], {}
    for index, s in enumerate(found):
        if selections is not None and s["name"] in selections:
            selection = selections[s["name"]]
        else:
            try:
                selection = config.load_session(cfg, s["name"], required=False)
            except config.Error:
                selection = None
        word = state_word(s, cfg, records) if words is None else words[index]
        rows.append([s["name"], project_name(s.get("repo")), word,
                     menu.tally(tallies.get(s["name"])),
                     menu.running_for(selection["orchestrator"], menu.stand_in_main(selection))
                     if selection else "?",
                     ",".join(selection["workers"]) if selection else "?",
                     terminal.format_age(time.time() - s["created"])])
        if s.get("legacy"):
            notes[s["name"]] = "legacy"
    texts = [terminal.state_text(row[2], beside=True) for row in rows]
    fixed = [0, 1, 3, 4, 6]
    natural = [max([terminal.cells(row[i]) for row in rows] + [terminal.cells(LIST_HEADERS[i])])
               for i in fixed]
    # natural is [name, project, tally, orchestrator, age]; the workers take
    # what is left beside them, wrapped at commas onto a continuation under
    # the workers column where they do not fit. Every width is sized once
    # here, from all the rows, so no column drifts from row to row.
    state_room = max([terminal.cells(line) for line in texts] +
                     [terminal.cells(LIST_HEADERS[2])])
    gutter = 2
    workers_room = max(1, width - sum(natural) - state_room - gutter * 6)
    if workers_room < 12:
        # The seven columns cannot stand side by side here: the header names
        # the seat and its project, and the state, tally, orchestrator, age
        # and workers ride their own lines under it, every name whole.
        return _narrow_table(rows, texts, notes, natural, width, gutter)
    wrapped = [_wrap_workers(row[5], workers_room) for row in rows]
    workers_width = max([terminal.cells(chunks[0]) for chunks in wrapped] +
                        [terminal.cells(LIST_HEADERS[5])])
    widths = [natural[0], natural[1], state_room, natural[2], natural[3],
              workers_width, natural[4]]
    header = terminal.table_row(LIST_HEADERS, widths, "", ["dim"] * 7)
    # a wrapped worker list continues under the workers column, the way a
    # wrapped title continues under the title column in `ak run status`
    worker_col = sum(widths[:5]) + gutter * 5
    groups = []
    for row, text, chunks in zip(rows, texts, wrapped):
        kinds = [None, None, terminal.state_colour(row[2]), None, None, None, "dim"]
        line = terminal.table_row([*row[:2], text, row[3], row[4], chunks[0], row[6]],
                                  widths, "", kinds)
        if notes.get(row[0]):
            line += "  " + notes[row[0]]
        groups.append([line.rstrip()] + [" " * worker_col + extra for extra in chunks[1:]])
    return header, groups


def print_slice():
    """The listing's last line: where the agents run, wrapped to the same layout as the rows."""
    for line in terminal.wrap(slice_line(), terminal.content_width()):
        print(terminal.styled(line, "dim"))


def cmd_list(argv):
    why = "--why" in argv
    if [arg for arg in argv if arg != "--why"] or argv.count("--why") > 1:
        raise config.Error("usage: ak orch list [--why]")
    found = listing()
    if not found:
        print("no orchestrator session; `ak orch <name>` starts one")
        print_slice()
        return 0
    from . import handback, menu  # here, not at the top: menu imports this module
    cfg = config.load()
    # the same tally each seat's menu row carries, from the one pass over the records every
    # seat's word, bar and `--why` block read too
    records = menu.run_records()
    tallies = handback.seat_tallies(state for _, state in records)
    # each seat's record is read once here and carried into the table, which
    # would otherwise read every seat again for the same rows
    selections, warnings = {}, []
    for s in found:
        try:
            selections[s["name"]] = config.load_session(cfg, s["name"], required=False)
        except config.Error as exc:
            selections[s["name"]] = None
            warnings.append(str(exc))
    announced = [_announce_observed(s, cfg, records) for s in found] if why else None
    header, groups = list_table(
        found, cfg, tallies, terminal.content_width(), selections, records,
        [decision["word"] for _, decision, _ in announced] if announced is not None else None)
    print(header)
    for s, group, item in zip(found, groups, announced or [None] * len(found)):
        print("\n".join(group))
        if item is not None:
            # the checkout path and the seat's explanations, under its own row
            print(f"  path: {s['path']}")
            print("\n".join(_explain_lines(*item)[1:]))
    print_slice()
    for warning in warnings:
        print(f"WARN {warning}", file=sys.stderr)
    return 0


def mark_owner_closed(name):
    """The mark `ak orch stop` and a pause script leave on a seat the owner ended on purpose.

    The seat stays closed: no hand-back reopens it, and the endings wait for the owner's own
    reopening instead.  A launch under the name clears it again.  A line still owed to the
    harness ended, to go on with what an earlier end cut off (`reopen`, `watch.revive`), goes
    with it: the reopen after this one goes on with nothing.
    """
    from . import watch
    watch.seat_write(name, stopped_at=time.time(), closed_by_owner=True,
                     usage_wait=None, usage_refusal=None, midturn=None, owed_lines=None)


def session_owned_files(name):
    """Every `<kind>-<name>.*` file this seat owns, for a known per-seat kind -- under its name,
    or under an old one a rename left leading to it, since a rename does not move its rulebook.

    The kind is the first component and the name the rest, so stopping `fix`
    takes `hook-fix.json` but leaves `session-atoll-fix.json`, `browser-tabs.json`
    and `<provider>-reset.json` alone. The seat-state file is included: a rename
    moves it, and `forget_seat` writes the stop mark back into it, the one record
    a later hand-back still reads.
    """
    name = config.normalize_session(name)
    if not isinstance(name, str) or not name or not config.STATE.is_dir():
        return []
    names = {name} | {old for old, now in config.session_aliases().items() if now == name}
    found = []
    for path in config.STATE.iterdir():
        owner = config.seat_file_owner(path)
        if owner and owner[1] in names and path.is_file() and not path.is_symlink():
            found.append(path)
    return found


def cmd_stop(argv, forget=True):
    """Stop a seat and everything it runs; stop it again and it is gone, but not without `forget`.

    The first stop ends the seat and keeps it: the tmux session goes -- under the seat's own
    typing lock, so a line being typed into it finishes first -- and then every run it launched
    is stopped the way `ak run stop` stops one, each run's checkout and local branch go with it,
    and the tabs the seat or its runs opened close.  The seat goes first so every menu has it
    stopped while its runs go, each up to STALL_KILL_WAIT inside kill_tree.
    Its record and state files stay, the stop mark in the seat file, so its row keeps its
    number a week, reading `idle` (`listing`, `ghost`, `watch.session_state`): the number
    reopens the conversation where it stopped, and a
    hand-back for a run of its waits for that (`watch.seat_closed_by_owner`).  The run
    directories stay, their results collected by age; a card Discord would not take the edit
    for stays, for the tick to close; browser tabs with no recorded opener are left to the
    idle rule.

    A stop on a seat already stopped -- `x` on the past screen, `ak orch stop` again -- is the
    other half, `forget_seat`, and so is the sweep a week after the stop.  A
    record is enough on its own to stop, whether or not tmux still has the session; a session
    with no record -- made by hand, or from before agentkit kept records -- has nothing to
    keep and no number to reopen it, so its one stop is the whole stop.
    """
    if len(argv) != 1:
        raise config.Error("usage: ak orch stop <name>")
    name, _ = config.followed_session(argv[0])
    config.check_stop_owner(name)
    from . import notify, watch
    # Stopping the session this runs in -- `ak orch stop` from the seat
    # itself -- hangs this very process up halfway through, and the menu redraws the moment
    # the attach drops: so the mark is written before the kill, with SIGHUP ignored across
    # it and all that follows, which says nothing: a print to the dead pane would end it.
    old = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    removed = gone_with = False
    warn = lambda line: print(line, file=sys.stderr)
    try:
        from . import stop
        # A stop and automatic boot recovery must agree on whether this seat exists.
        with watch.state_lock():
            session = find(name)
            record = records().get(name)
            if not session and not record:
                known = ", ".join(s["name"] for s in listing()) or "none"
                raise config.Error(f"no orchestrator session {name!r} (running: {known})")
            again = not session and watch.seat_closed_by_owner(name)
            if again:
                # stopped already: off the list now rather than when the sweep comes
                if forget:
                    forget_seat(name, record, warn)
                    removed = True
            else:
                # Under the seat's typing lock, the one a rename takes: a line under way
                # finishes into this seat before it closes, and one waiting finds it closed.
                with notify.session_lock(name):
                    # the owner ended this seat: a run of its that finishes later, or is still
                    # going, brings it back through neither handback.announce nor the tick, until
                    # a seat is launched under the name again.  The hand-back reads
                    # `closed_by_owner` for the same decision, a pause script's mark as well;
                    # it goes in ahead of the kill, so a hand-back meeting the session gone
                    # finds the seat closed.
                    mark_owner_closed(name)
                    if session:
                        rc, out = tmux_out("kill-session", "-t", f"={name}",
                                           socket=seat_socket(session))
                        if rc != 0:
                            raise config.Error(f"could not stop the session {name}: {out}")
                        # after the kill: a reader the mark above woke may have seen it alive
                        live_sync.touch_seats_moved()
                        gone_with = config.current_session() == name
                        from . import statusbar   # here, not at the top: its module imports this one
                        statusbar.retell(session)   # no other bar names or counts it any more
        with ExitStack() as quiet:
            if gone_with:
                quiet.enter_context(redirect_stdout(io.StringIO()))
                quiet.enter_context(redirect_stderr(io.StringIO()))
            # outside the lock: nothing a run's stop touches is the seat's state, and a slow
            # Discord holds up no tick
            if again:
                # what its first stop left running, no more: a checkout kept since is kept on purpose
                stop.stop_owned_runs(name)
            else:
                watch.forget(name)   # its stall record and open question go with the owner's stop
                stop.release_session(name)
                if not record:
                    # tmux alone held it: no record to keep, no number to reopen it
                    forget_seat(name, {}, warn)
                    removed = True
            notify.forget_card(name)
            print(f"{'removed' if removed else 'stopped'} {name}")
    finally:
        signal.signal(signal.SIGHUP, old)
    return 0


def cmd_rename(argv):
    """`ak orch rename <new>` renames the seat this runs in; `rename <old> <new>` any seat."""
    auto = "--auto" in argv
    argv = [arg for arg in argv if arg != "--auto"]
    if len(argv) == 1:
        old = config.current_session()
        if not old:
            raise config.Error("ak orch rename <new> renames the session it runs in, and this is "
                               "not one; use ak orch rename <old> <new>")
        new = argv[0]
    elif len(argv) == 2:
        old, new = config.resolve_session(config.typed_session(argv[0])), argv[1]
    else:
        raise config.Error("usage: ak orch rename [--auto] [OLD] NEW")
    if new.startswith("-"):
        raise config.Error(f"not a session name: {new!r}")
    new = rename(old, new, auto=auto)
    if new is None:
        print(f"seat is already named {config.resolve_session(old)}")
    else:
        print(f"renamed {old} -> {new}")
    return 0


def cmd_project(argv):
    """File a seat under a project; its runs' votes no longer move it until it is filed again."""
    if len(argv) == 1:
        name = config.current_session()
        if not name:
            raise config.Error("ak orch project <checkout> files the session it runs in, and this is "
                               "not one; use ak orch project <seat> <checkout>")
        checkout = argv[0]
    elif len(argv) == 2:
        name, checkout = config.resolve_session(config.typed_session(argv[0])), argv[1]
    else:
        raise config.Error("usage: ak orch project [<seat>] <checkout>")
    stands = listed()
    found = checkouts(stands)
    repo = next((path for path in found if path.name == checkout), None)
    if repo is None:
        matches = [path for path in found if path.name.casefold() == checkout.casefold()]
        if len(matches) > 1:
            known = ", ".join(str(path) for path in matches)
            raise config.Error(f"ambiguous checkout: {checkout!r} (checkouts: {known})")
        repo = matches[0] if matches else checkout_of(os.path.expanduser(checkout), stands)
    if repo is None:
        known = ", ".join(str(path) for path in found) or "none"
        raise config.Error(f"not a checkout: {checkout!r} (checkouts: {known})")
    from . import notify
    with notify.session_lock(name) as name:
        if config.update_session(name, repo=str(repo), filed=True) is None:
            raise config.Error(f"no orchestrator session {name!r}")
    print(f"filed {name} under {repo.name}")
    flight = in_flight(name, repo, stands)
    print(f"in flight on {repo.name}, plan around it:" if flight
          else f"nothing else in flight on {repo.name}")
    room = terminal.layout_width() - 4
    for seat, lines, files, repairs, sites, pr_files in flight:
        for part in terminal.wrap(seat, room + 2):
            print(f"  {part}")
        for line in lines:
            for part in terminal.wrap(f"plan: {line}", room):
                print(f"    {part}")
        for label, paths, spaced in (("review follow-ups", sites, True),
                                     ("repairing flaky tests", repairs, False),
                                     ("PR files at preflight", pr_files, True),
                                     ("changing", files, False)):
            if paths:
                for part in terminal.wrap(f"{label}: {', '.join(sorted(paths))}", room, spaced=spaced):
                    print(f"    {part}")
    if suite_times.unreported(repo):
        # `~` holds each space of the line a runner prints, so wrapping at any width neither
        # closes up nor breaks at the two ak reads
        runner = re.sub(r"`[^`]*`", lambda span: span[0].replace(" ", "~"), suite_times.RUNNER)
        for part in terminal.wrap(
                "this project's suite reports no tests to ak, so a landing cannot retry or narrow "
                "a red by the tests that failed, the suite is cut into pieces by count instead "
                f"of by time, and a round runs none of the change's tests: {runner}",
                terminal.layout_width()):
            print(part.replace("~", " "))
    return 0


def _flaky_test(repair):
    """Only a flaky repair's command names a file. Other commands are shell scripts."""
    if not isinstance(repair, dict) or repair.get("revert"):
        return None
    flaky = repair.get("flaky")
    if flaky is True or run_record.finite_number(flaky) and flaky > 0:
        test = run_record.text(repair, "command")
        if test and "\0" not in test and suite_times.runner_path(test):
            return test


def _review_site(state):
    """Only hand_in.item_text's site, never followup_place's fallback first line."""
    from . import handback
    followup = state.get("followup")
    if (not isinstance(followup, dict) or transitions.run_kind(state) != "follow-up"
            or state.get("tidy_suite")):
        return None
    if text := run_record.text(followup, "text"):
        site = handback.followup_place(text)
        path, _, line = site.rpartition(":")
        if (text.rstrip().startswith(f"{site} - ")
                and re.fullmatch(r"[1-9][0-9]*", line) and site.isprintable()
                and path == path.strip() and not re.search(r":\d", path)
                and all(part not in ("", ".", "..") for part in path.split("/"))):
            return site


def _preflight_pr_files(state):
    """Tracked paths between the merge base and PR head seen at preflight, before a worktree."""
    from . import prompts
    review_pr = state.get("review_pr")
    key = (transitions.pr_key(review_pr)
           if isinstance(review_pr, str) and transitions.PR_PARTS.fullmatch(review_pr) else None)
    opts = state.get("launch_opts")
    commits = state.get(run_record.PREFLIGHT_PR_COMMITS)
    pair = (prompts.commit_pair(commits.get("base_sha"), commits.get("head_sha"))
            if isinstance(commits, dict) else None)
    repo = run_record.text(state, "repo")
    if (state.get("worktree") or not key or not pair or not repo or not os.path.isdir(repo)
            or transitions.run_kind(state) not in ("PR", "seat PR") or state.get("tidy_suite")
            or ("launch_opts" in state and (not isinstance(opts, dict)
                                            or transitions.pr_key(opts.get("--review-pr")) != key))
            or (state.get("pr") is not None and transitions.pr_key(state.get("pr")) != key)
            or (state["own_pr"] is not True if "own_pr" in state
                else not run_record.text(state, "own_orchestrator"))):
        return []
    base, head = pair
    _, local_env = _project_git_env()
    env = {**local_env, "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_SHALLOW_FILE": os.devnull, "GIT_GRAFT_FILE": os.devnull}
    env.pop("GIT_REPLACE_REF_BASE", None)
    git = ["git", "-C", repo, "--no-replace-objects", "-c", "core.fsmonitor=false"]
    run = partial(_project_git, env=env, deadline=time.monotonic() + 10)
    try:
        checked = [line.split()[:2] for line in run(
            [*git, "cat-file", "--batch-check"],
            data=f"{base}\n{head}\n".encode()).decode().splitlines()]
        if (checked != [[base, "commit"], [head, "commit"]]
                or not run([*git, "rev-list", "--missing=allow-any", "--ancestry-path",
                            "-n", "1", f"{base}..{head}"]).strip()):
            return []
        out = run([*git, "-c", "diff.relative=false", "diff-tree", "--no-commit-id",
                   "-r", "--name-only", "-z", "--no-renames", base, head, "--"])
    except (OSError, subprocess.SubprocessError):
        return []
    return [path for path in os.fsdecode(out).split("\0") if path.strip() and path.isprintable()]


def in_flight(name, repo, stands=None):
    """What the other seats have in flight on that checkout, so two sessions never build the
    same thing unaware: [(seat, open plan lines, changed files, flaky tests, review sites, preflight PR files)] by name.

    A seat counts when it is filed under the checkout or has a going run on it, whatever it is
    filed under.  Its open lines are its plan's open ones (`plan.is_open`), of a seat filed
    elsewhere only those written on this checkout; its files are what its going runs on the
    checkout change against their base, committed or not, or a queued run's task `files:`.
    Repairs name flaky tests, review follow-ups name sites and queued own PRs name preflight files.
    A seat with nothing is left out.
    A going run launched from no seat counts as `run <id>`.
    Every repo is filed against one look at ~/code (`stands`, as `checkout_of` takes it),
    however many seats and runs there are.
    """
    from . import menu, watch  # here, not at the top: menu imports this module
    stands = listed() if stands is None else stands
    target = checkout_of(repo, stands)
    if not target:
        return []
    filed = {seat for seat, record in config.session_records().items()
             if checkout_of(record.get("repo"), stands) == target}
    seats = {seat: (set(), set(), set(), set()) for seat in filed if seat != name}
    rows = []
    for directory, state in run_record.matching(transitions.may_be_going):
        if not transitions.going(state):
            continue
        seat = transitions.launched_session(state)
        if (seat != name and not menu.smoke_run(state)
                and checkout_of(state.get("repo"), stands) == target):
            work = set(), set(), set(), set()
            if seat:
                work = seats.setdefault(seat, work)
            files, repairs, sites, pr_files = work
            files.update(changed_files(state, directory))
            if test := _flaky_test(state.get("repair")):
                repairs.add(test)
            if site := _review_site(state):
                sites.add(site)
            pr_files.update(_preflight_pr_files(state))
            if not seat and any(work):
                rows.append((f"run {directory.name}", [], *work))
    for seat, work in seats.items():
        lines = []
        for line in watch.plan_text(seat).splitlines():
            written = plan.LINE.match(line.strip())
            if plan.is_open(line) and (seat in filed or written and checkout_of(
                    plan.place(seat, written["project"]), stands) == target):
                lines.append(plan.BOX.sub("", line, count=1).strip())
        if lines or any(work):
            rows.append((seat, lines, *work))
    return sorted(rows)


# With SIGCHLD ignored or a handler reaping children, Popen can report zero for a
# failed Git. Only then give Git a parent that can wait for it. Nothing from the
# request goes on Python's command line or through its environment decoding.
_WAIT_FOR_GIT = """import marshal, signal, struct, subprocess, sys
signal.signal(signal.SIGCHLD, signal.SIG_DFL)
argv, env, data, streams = marshal.loads(sys.stdin.buffer.read())
try:
    done = subprocess.run(argv, env=env, input=data, stderr=streams,
                          stdin=subprocess.DEVNULL if data is None else None)
except OSError as error:
    status = 0, error.errno
else:
    status = done.returncode, 0
sys.stderr.buffer.write(struct.pack("ii", *status))
"""


def _project_git(argv, env, deadline, data=None, streams=subprocess.PIPE):
    """Read Git output by the worktree's deadline, cancelling the group on any failure."""
    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired(argv, 0)
        return left

    remaining()
    command = argv
    supervised = signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL
    if supervised:
        command = [sys.executable, "-I", "-S", "-c", _WAIT_FOR_GIT]
        raw_env = {os.fsencode(k): os.fsencode(v) for k, v in env.items()}
        data = marshal.dumps((list(map(os.fsencode, argv)), raw_env, data, streams))
        env = {k: env[k] for k in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",
                                   "DYLD_FALLBACK_LIBRARY_PATH") if k in env}

    # Only the leader ever signals its group. Close its pipe before waiting
    # on either child, even if Git failed to exec or the read was interrupted.
    with ExitStack() as children, subprocess.Popen(
            ["/bin/sh", "-c", "read -r ok || kill -KILL 0"], process_group=0, env={},
            stdin=subprocess.PIPE, bufsize=0, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL) as leader, leader.stdin:
        # Popen.__exit__ can skip reaping on KeyboardInterrupt.
        children.callback(leader.wait)
        proc = children.enter_context(subprocess.Popen(
            command, env=env, process_group=leader.pid, stdout=streams,
            stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
            stderr=subprocess.PIPE if supervised else streams))
        children.callback(proc.wait)

        # communicate and wait both call _wait inside their KeyboardInterrupt
        # handlers, assuming the child received Ctrl-C too. This group didn't.
        wait, prior = proc._wait, sys.exception()

        def wait_for_git(timeout):
            if isinstance(exc := sys.exception(), KeyboardInterrupt) and exc is not prior:
                leader.stdin.close()
            return wait(timeout=timeout)

        proc._wait = wait_for_git
        try:
            output, report = proc.communicate(input=data, timeout=remaining())
        finally:
            del proc._wait
        remaining()
        code = proc.returncode
        if supervised and not code:
            if len(report) != struct.calcsize("ii"):
                raise subprocess.SubprocessError("missing Git status")
            code, error = struct.unpack("ii", report)
            if error:
                raise OSError(error, os.strerror(error))
        if code:
            raise subprocess.CalledProcessError(code, argv)
        leader.stdin.write(b"ok\n")
        return output


def _project_git_env():
    """Checkout and offline Git environments with inherited repo-local selectors dropped."""
    dropped = {*gitcall.LOCAL_ENV, "GIT_QUARANTINE_PATH"} - set(gitcall.CALLER_CONTROLS)
    checkout_env = {k: v for k, v in os.environ.items() if k not in dropped}
    return checkout_env, {**checkout_env, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "",
                          "GIT_OPTIONAL_LOCKS": "0"}


def changed_files(state, directory):
    """Tracked paths a run's worktree changes from its fork, committed or not; before it
    has a worktree, the pathspecs its saved task's `files:` allows."""
    tree, base = state.get("worktree"), state.get("base_sha")
    if tree and base and os.path.isdir(tree):
        git = ["git", "-C", tree]
        diff = ["diff", "--name-only", "-z", "--no-renames"]
        checkout_env, local_env = _project_git_env()
        run = partial(_project_git, deadline=time.monotonic() + 10)
        failed = set()

        def probe(ref):
            if ref in failed:
                return False
            try:
                # Probe only the target tree, even on Git too old for GIT_NO_LAZY_FETCH.
                # Leave the monitor, filters and .gitmodules to the ordinary worktree diff.
                run([*git, "-c", "core.fsmonitor=false", *diff, "--cached",
                     "--no-ext-diff", "--ignore-submodules=all", ref, "--"],
                    env=local_env, streams=subprocess.DEVNULL)
            except subprocess.CalledProcessError:
                failed.add(ref)
                return False
            return True

        # The run's index is another seat's: refreshing it for a touched path would rewrite it,
        # so a path whose stat alone changed stays listed until its content is compared.
        worktree = ["-c", "diff.autoRefreshIndex=false", "diff", "--no-renames", "--no-textconv",
                    "--no-ext-diff", "-z"]
        unlocked = {**checkout_env, "GIT_OPTIONAL_LOCKS": "0"}
        # Per-path magic, unlike a global setting, leaves Git run by a project's filters as it was:
        # literal, and case-sensitive over the whole path even under the caller's icase setting.
        # Git reads the caller's literal setting as false when empty, no, off or zero.
        setting = os.environ.get("GIT_LITERAL_PATHSPECS", "").strip().lower()
        literal = setting not in ("false", "no", "off") and bool(setting.strip("+-0xkmg"))

        def edited(ref, paths):
            # -G^ matches any changed line, blank or binary, through the project's own filters.
            specs = paths if literal else [f":(literal,prefix:{len(os.fsencode(p))}){p}"
                                           for p in paths]
            try:
                out = run([*git, "-c", "core.fsmonitor=false", *worktree, "--name-only", "--text",
                           "-G^", ref, "--", *specs], env=unlocked)
            except subprocess.CalledProcessError:
                return set(paths)
            except OSError as error:
                if error.errno != errno.E2BIG or len(paths) < 2:
                    raise
                half = len(paths) // 2
                return edited(ref, paths[:half]) | edited(ref, paths[half:])
            return set(os.fsdecode(out).split("\0"))

        def worktree_diff(ref):
            out = run([*git, *worktree, "--raw", "--no-abbrev", ref, "--"], env=unlocked)
            fields = os.fsdecode(out).split("\0")
            raw = {path: meta[1:].split() for meta, path in zip(fields[::2], fields[1::2])}
            # A file (not a gitlink) only touched shows as modified, mode kept and content unhashed.
            touched = {path: old for path, (mode, new_mode, old, new, status) in raw.items()
                       if status == "M" and mode == new_mode and int(mode, 8) != 0o160000
                       and not new.strip("0")}
            if not touched:
                return list(raw)
            try:
                out = run([*git, "rev-list", "--objects", "--no-object-names", "--no-walk",
                           "--missing=allow-any", "--stdin"], env=local_env,
                          data="".join(f"{blob}\n" for blob in set(touched.values())).encode())
            except subprocess.CalledProcessError:
                return list(raw)
            local = set(out.decode().split())
            # Without the old content locally, or a comparison Git can make, the raw word stands.
            checked = [path for path, blob in touched.items() if blob in local]
            same = set(checked) - edited(ref, checked) if checked else set()
            return [path for path in raw if path not in same]

        def resolve_head():
            try:
                out = run([*git, "-c", "core.fsmonitor=false", "rev-parse", "--verify",
                           "--quiet", "HEAD^{commit}"], env=local_env)
            except subprocess.CalledProcessError:
                return None
            return os.fsdecode(out).strip() or None

        def forks(ref):
            try:
                out = run([*git, "-c", "core.fsmonitor=false", "merge-base", "--all",
                           ref, "HEAD"], env=local_env)
            except subprocess.CalledProcessError:
                return []
            return list(dict.fromkeys(os.fsdecode(out).split()))

        def newer_fork():
            """Where the worktree last took in its target, when that is past the recorded base."""
            target = run_record.text(state, "target") or ""
            upstream = "origin/" + target.removeprefix("origin/")
            # However Git stores it, `origin/HEAD` is no branch: it follows origin's default one.
            if upstream != state.get("base") or upstream == "origin/HEAD":
                return None
            ref = f"refs/remotes/{upstream}"
            try:
                # Only a ref of this very name that is no alias answers with the name alone:
                # never `main~1` or a lookalike.
                out = run([*git, "-c", "core.fsmonitor=false", "for-each-ref",
                           "--format=%(objectname) %(symref)%(refname)", ref], env=local_env)
                tip, _, name = os.fsdecode(out).removesuffix("\n").partition(" ")
                if name != ref:
                    return None
                found = bases if tip == base else forks(tip)
                if len(found) != 1 or found == bases:
                    return None
                run([*git, "-c", "core.fsmonitor=false", "merge-base", "--is-ancestor",
                     base, found[0]], env=local_env)
            except subprocess.TimeoutExpired:
                raise
            except (OSError, ValueError, subprocess.SubprocessError):
                # A name no command line can carry, holding a NUL or too long, names no ref.
                return None
            return found[0]

        try:
            bases = forks(base)
            # A fork past the recorded base needs HEAD to descend from that base, given in full.
            if bases == [base] and (fork := newer_fork()) and probe(fork):
                return worktree_diff(fork)
            head = None
            if len(bases) == 1 and probe(bases[0]):
                return worktree_diff(bases[0])
            if len(bases) > 1:
                head = resolve_head()
                if head and all(probe(ref) for ref in (*bases, head)):
                    # Exclude paths inherited from any best common ancestor, while keeping
                    # outstanding work relative to HEAD (including a local revert to one).
                    common = set(worktree_diff(bases[0]))
                    for ref in bases[1:]:
                        if not common:
                            break
                        common &= set(worktree_diff(ref))
                    return sorted(common | set(worktree_diff(head)))
            if probe(base):
                return worktree_diff(base)
            head = head or resolve_head()
            if head and probe(head):
                return worktree_diff(head)
            return []
        except (OSError, subprocess.SubprocessError):
            return []
    from . import task
    try:
        return task.task_files(directory / "task.md")
    except (OSError, ValueError, config.Error):
        return []


USAGE = ("usage: ak orch [name] [--model NAME] [--workers A,B] [--dry-run] | "
         "ak orch list [--why] | ak orch why NAME | "
         "ak orch stop <name> | ak orch rename [--auto] [OLD] NEW | "
         "ak orch project [<seat>] <checkout>")


def parse(argv):
    """The name and selection flags may come in either order."""
    name, forced, forced_workers, dry_run, i = None, None, None, False, 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--dry-run":
            dry_run, i = True, i + 1
        elif arg == "--model":
            if i + 1 >= len(argv):
                raise config.Error("--model needs a model name")
            forced, i = argv[i + 1], i + 2
        elif arg == "--workers":
            if i + 1 >= len(argv):
                raise config.Error("--workers needs a comma-separated list of model names")
            forced_workers, i = argv[i + 1], i + 2
        elif arg.startswith("-") or name is not None:
            raise config.Error(f"{USAGE}  (got {arg!r})")
        else:
            name, i = session_name(arg), i + 1
    return name, forced, forced_workers, dry_run


# What a seat nobody named is called until its orchestrator names it for its job: a character of
# Star Wars: The Clone Wars, one word each, so the menu reads names rather than `new-35`.
CHARACTERS = tuple("""
    ahsoka anakin skywalker kenobi yoda windu plo fisto luminara barriss aayla shaak quinlan
    mundi koth gallia piell ropal sinube nahdar vebb jocasta huyang katooni petro zatt ganodi
    byph gungi kalifa jinx tiplar tiplee krell
    rex cody wolffe gregor fives echo hevy cutup droidbait jesse kix hardcase tup dogma appo
    waxer boil bly gree ponds thire fox denal sinker boost comet colt slick keeli hunter
    wrecker crosshair tech nala lama taun
    dooku sidious palpatine ventress asajj maul savage opress talzin feral viscus daka karis
    grievous gunray nute tambor poggle durd lok kalani trench tuuk whorm loathsom sobeck
    tamson riff karina
    padme amidala bail organa mothma chuchi riyo onaconda farr clovis rush deechi burtoni
    amedda lott dod tarkin yularen argyus ackbar nossor tandin
    satine korkie almec vizsla kryze bokatan rook kast saxon gar
    steela gerrera saw lux bonteri mina dendup rash cham syndulla numa gobi binks tarpals
    lyonie tarfful chewbacca garnac dar smug
    bane embo aurra bossk latts dengar highsinger robonino sugi seripas rumi moralo derrown castas
    shahan twazzi todo boba hondo gwarm pilf mukmuk falso
    jabba ziro rotta arok oruba marlo snootles miraj scintel agruss atai
    lawquane suu jek shaeeah zillo sionver boll gascon meebur wac artoo threepio letta jackar
    cassie cryar trace rafa martez
""".split())


def character_name(taken, pick=secrets.choice):
    """A name for a seat nobody named: one of CHARACTERS no seat or rename has, at random; once
    every one is, one of them made unique (`unique_name`)."""
    free = [name for name in CHARACTERS if name not in taken]
    return pick(free) if free else unique_name(pick(CHARACTERS), taken)


def unique_name(base, taken):
    """The base lowercased name made unique against taken names: `atoll`, then `atoll-2`.

    The number is kept inside NAME_CAP, the base giving way to it, so the name checked here is
    the very one `create` normalizes it to -- and never a name that is taken after all.
    """
    base = session_name(base or "")
    if not base or base not in taken:
        return base or None
    number = 2
    while True:
        name = session_name(f"{base[:NAME_CAP - len(str(number)) - 1]}-{number}")
        if name not in taken:
            return name
        number += 1


def ask_name(taken, default=None, auto=False, screen=None):
    """`Name:` or `Name [default]:`, until there is one. Esc goes back.

    A seat is what the user calls it: the menu row, the status bar, the Discord title and the
    file the selection lives in are all this one word, so nothing here invents it.  Enter takes
    the default; an empty answer with no default asks again, and so does a name another seat
    already has. End of input (a script, a Ctrl-D) is the way out: None, and the caller goes
    back where it came from. With `auto`, Enter and end of input answer None for an automatic
    name; only Esc goes back. Typed on the menu's keys, the answer Enter takes is in the field,
    dim -- `auto`, or the default -- until a key replaces it. With `screen`, the field and
    any refusal sit inside its frame, above the keys.
    """
    if default:
        taken = taken - {old for old, target in config.session_aliases().items()
                         if target == default}
    prompt = "Name (Enter: auto): " if auto else f"Name{f' [{default}]' if default else ''}: "
    note = ""

    def draw(line):
        body = [line, *(terminal.styled("  " + part, "dim") for part in
                        terminal.wrap(note, terminal.layout_width() - 2) if note)]
        terminal.frame(screen, body)
        return 3

    while True:
        line = (terminal.field("  Name: " if screen else "Name: ",
                               "auto" if auto else default or "", around=draw if screen else None)
                if terminal.taken()
                else terminal.readline(prompt))
        if line is None:
            if not sys.stdout.isatty():
                print()
            return None
        raw = line.strip()
        if not sys.stdout.isatty():
            print()
        if raw == terminal.ESC:
            return BACK
        if terminal.is_sequence(raw):
            continue
        if auto and not raw:
            return None
        name = session_name(raw or default or "")
        if not name:
            note = "a session needs a name"
        elif name in taken:
            note = f"a session named {name} is already there; pick another name"
        else:
            return name
        if not screen or not terminal.taken():
            print(note)


def prompt_orchestrator(cfg, default, providers, reason):
    """Orchestrator first: a number or a model name. Enter takes the default; Esc goes back.

    Every model is a choice.  When `choose()` gave a WARN, it follows the bracket in its own
    words; otherwise nothing follows.
    """
    names = config.offered(cfg)
    suffix = f" ({reason})" if reason.startswith("WARN") else ""
    answer = terminal.ask("Orchestrator", default, names, read=_seat_read, suffix=suffix)
    if answer is None:
        return BACK
    if answer == "":
        return default
    return answer


def prompt_workers(cfg):
    """Workers second: names or numbers separated by spaces or commas, or all.

    Every model is a choice, and Enter takes the default workers.  The visible prompt is
    `Workers [` followed by that list.  The parser is handed to `terminal.ask` so invalid input
    repeats the same choices and prompt, including its usual `not a choice` line.
    """
    names = config.offered(cfg)
    default = " ".join(cfg["defaults"]["workers"])

    def answer(raw):
        if raw.strip().lower() == "all":
            return names.copy()
        parts = [part for part in re.split(r"[\s,]+", raw.strip()) if part]
        if not parts:
            return None
        selected = []
        for part in parts:
            if part.isdigit() and 1 <= int(part) <= len(names):
                name = names[int(part) - 1]
            else:
                matches = [name for name in names if name.lower() == part.lower()]
                if len(matches) != 1:
                    return None
                name = matches[0]
            if name in selected:
                return None
            selected.append(name)
        return selected or None

    print()
    picked = terminal.ask("Workers", default, names, read=_seat_read, allow=answer)
    if picked is None:
        return BACK
    if picked == "":
        return list(cfg["defaults"]["workers"])
    return [picked] if isinstance(picked, str) else picked


ROLE_HEADS = ("orchestrates", "builds", "reviews")


class RoleRefusal(str):
    """Screen role refusal whose display names shorten to fit tight phone frames."""

    def __new__(cls, text, render=None):
        self = super().__new__(cls, text)
        self._render = render
        return self

    def fit(self, width, limit):
        if not self._render or len(terminal.wrap(self, width)) <= limit:
            return str(self)
        lo, hi, best = 1, max(1, terminal.cells(self)), self._render(1)
        while lo <= hi:
            mid = (lo + hi) // 2
            text = self._render(mid)
            if len(terminal.wrap(text, width)) <= limit:
                best, lo = text, mid + 1
            else:
                hi = mid - 1
        return best


def role_note(cfg, stuck, providers):
    """Concise display-name refusal for `stuck` `[(model, "build"|"review")]`, or ""."""
    active, reasons = [], []
    try:
        for name, role in stuck:
            harness = cfg["models"][name]["harness"]    # an incomplete entry's reason is `unready`'s
            display = terminal.plain(config.harness_name(harness)) or terminal.plain(harness)
            unready = usage.unready(cfg, name, providers)
            if role == "review" and staffing.known(cfg, name) and staffing.barred_reviewer(cfg, name):
                reason = ("harness", display, "'s manifest has a malformed workspace entry")
            elif role == "review" and not name:
                reason = ("text", "its config.toml key is empty")
            elif unready:
                clean = terminal.plain(unready)
                reason = (("harness", display, clean[len(harness):])
                          if clean.startswith(f"{harness} ") else ("text", clean))
            else:
                continue
            active.append((name, role))
            if reason not in reasons:
                reasons.append(reason)
    except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""
    if not reasons:
        return ""
    models = list(dict.fromkeys(name for name, _ in active))
    roles = list(dict.fromkeys(role for _, role in active))
    label = (terminal.plain(config.model_name(cfg, models[0])) or "unnamed model"
             if len(models) == 1 else "")
    kinds = {"build": "builders", "review": "reviewers"}[roles[0]] if len(roles) == 1 else "models"
    can = " or ".join(roles)

    def render(cap=None):
        trim = lambda text: terminal.cut(text, cap) if cap is not None else text
        whys = []
        for reason in reasons:
            if reason[0] == "harness":
                whys.append(f"{trim(reason[1])}{reason[2]}")
            else:
                whys.append(reason[1])
        why = whys[0] if len(whys) == 1 else f"{whys[0]} and {len(whys) - 1} more"
        return (f"{trim(label)} cannot {can}: {why}" if len(models) == 1
                else f"no marked {kinds} can {can}: {why}")

    return RoleRefusal(render(), render)


@look.one_look()
def role_refusal(cfg, selected, providers):
    """Use the launch's pairing rules, with a sentence that fits under the marks on a phone.
    No reviewer forms no pair to refuse: a change then lands on its checks."""
    # 9 Dec 2026: say which model and why instead of "no allowed executor/reviewer pair".
    reviewers = selected.get("reviewers", selected["workers"])
    # Without executors the screen only needs runnable reviewers.
    builders = selected["workers"]
    if not reviewers or not staffing.pair_refusal(cfg, providers, builders or reviewers,
                                                  reviewers=reviewers):
        return ""
    try:
        stuck = []
        if builders and all(usage.unready(cfg, name, providers) for name in builders):
            stuck += [(name, "build") for name in builders]
        if all(usage.unready(cfg, name, providers) or staffing.barred_reviewer(cfg, name)
               or not staffing.known(cfg, name) for name in reviewers):
            stuck += [(name, "review") for name in reviewers]
        return role_note(cfg, stuck, providers) or "marked models cannot run here"
    except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError):
        return "marked models cannot run here"


def role_texts(selected, name, marks, offered, pool=False):
    """The orch, exec and review marks of one model's row, of `marks`: pick-one on and off, any
    on and off, then continue with; with `pool` (new seats' page), orchestrators use the
    any-number marks too.  With no executor marked every exec
    mark is open, the orchestrator's too: drawn filled it would read as the orchestrator marked
    to launch tasks to itself (the owner, 25 Nov 2026).
    A mark wins over `continue_with` in every role, decided here so no save keeps the two apart.
    A seat a tick moved off its main (`back_to`) reads that main marked and the model it runs
    continued with: the owner, 11 Dec 2026, "Marks stay true", the marks what
    the owner chose, the words what runs now (menu.config_body)."""
    table = selected.get("continue_with") or {}
    main, builds, reviews = (role_choices.names(selected, role, offered)
                             for role in config.ROLE_EFFORTS)
    moved = [selected["orchestrator"]] if selected.get("back_to") else []

    def text(role, group, on, off, now=()):
        return on if name in group else marks[4] if name in (*table.get(role, ()), *now) else off
    return (text("orchestrator", main, *(marks[2:4] if pool else marks[:2]), moved),
            text("workers", builds, *marks[2:4]), text("reviewers", reviews, *marks[2:4]))


def role_groups(cfg, selected, providers, **groups):
    """`selected` with `groups` (orchestrator, workers, reviewers) replaced, legacy reviewers
    copied first so the two columns are independent from the first flip; (`selected`, why)
    where the pair could not run (role_refusal) or a group names a model since removed from
    the config.  Dropping a legacy barred reviewer alone stays allowed once the remaining
    groups validate cleanly."""
    before = list(selected.get("reviewers", selected["workers"]))
    changed = {**selected, "reviewers": before, **groups}
    try:
        note = role_refusal(cfg, changed, providers)
    except config.Error as exc:
        return selected, str(exc)
    if note:
        # Clearing a legacy barred reviewer stays allowed even while another unrunnable mark remains.
        if list(groups) == ["reviewers"]:
            after = changed["reviewers"]
            dropped = [peer for peer in before if peer not in after]
            if dropped and all(peer in before for peer in after):
                try:
                    if all(staffing.barred_reviewer(cfg, peer) for peer in dropped):
                        return changed, ""
                except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError):
                    pass
        return selected, note
    return changed, ""


def role_mark(cfg, selected, name, column, providers, shown=None):
    """A proposed mark (role_groups), without mutating the saved groups when it cannot form a
    pair: set where the groups `shown` (`selected` where None) leave it off, else taken off.
    Either group may be left empty: with no executor the orchestrator builds everything."""
    if column == 0:
        return role_groups(cfg, selected, providers, orchestrator=name)
    role = "workers" if column == 1 else "reviewers"
    group, drawn = (one["workers"] if column == 1 else one.get("reviewers", one["workers"])
                    for one in (selected, shown or selected))
    on = name not in drawn
    if on:
        try:
            config.model(cfg, name)     # an incomplete entry takes no new mark
            if column == 2 and staffing.barred_reviewer(cfg, name):
                return selected, (role_note(cfg, [(name, "review")], providers)
                                  or "marked models cannot run here")
        except config.Error as exc:
            return selected, str(exc)
    return role_groups(cfg, selected, providers, **{role: (
        group if name in group else [*group, name]) if on else [
        peer for peer in group if peer != name]})


def calls_told(made):
    return "".join(f"{tool}\n{json.dumps(args)}\n\n" for tool, args in made)


def handover(name, record, old_model, plugin, owned, said, calls, resumes=None):
    """What seat `name` moving to another harness adds to its handover file, the one its rulebook
    points at (`config.seat_rulebook`): the conversation it leaves as its harness reads it back
    (`said`), or where that conversation's raw transcript is when its harness reads none back,
    then, moved mid-work, the calls since its owner last wrote (`calls`, else None), then where its
    work stood in ak, then the summary its harness last compacted it to with what was said since
    (`compacted`), then every word its owner said to it, whole, where those read: moving to
    resume one it had (`resumes`, its harness and id), those said in the ones it had after it
    alone, as it holds the rest.  Those intervening conversations precede the one it leaves.
    In two parts, its owner's words the second, "" where none read.  None where there are no
    turns, summary, calls or work in ak to hand over and its owner said nothing in the
    conversation it leaves, as on a new seat moved before its first word.
    """
    def dated(text, at, note=""):       # an entry opening on a line of when it was written
        return f"### {time.strftime(plan.STAMP, time.localtime(at))}{note}\n{text}\n\n"

    # The owner, 23 Dec 2026, of a session moved to another company: "that the session have all of
    # the context".  One message in eleven held a screenshot from their Mac, and where its copy
    # here is was told with that prompt alone, which no reader of their words is given.  `shown`
    # holds a card's question too, and a path in that is its model's, not theirs.
    def theirs(text, shown, at, note=""):
        try:
            files = "\n".join(f"ak: {line}" for line in macbridge.copies(text))
        except Exception:   # whatever the look raises, their words go on without it
            files = ""
        return dated(f"{shown}\n\n{files}" if files else shown, at, note)

    def turns(lines, model=old_model):
        return "".join(f"**{'user' if turn['who'] == 'user' else model}:** {turn['text']}\n\n"
                       for turn in lines)
    # The owner, 8 Dec 2026, approved handing over "the old program's own latest compaction
    # summary plus everything said since": the account of where the work stood that its model
    # last worked from, which `said` leaves out, dated to be read against the owner's words.
    try:
        summary = plugin.compacted(record, record.get("cwd"), owned) if plugin and owned else None
        if summary:
            text, at, since = summary
            stood = (f"## Where it stood when last compacted\n\n{dated(text, at)}"
                     f"### Said since\n\n{turns(since)}")
        else:
            stood = ""
    except Exception:       # whatever its reader raises, the move hands on the rest
        stood = ""
    from . import done_check, harness, macbridge, notify, questions, watch

    def conversations():
        seats = notify.conversations_of(name)
        start = next((at + 1 for at, one in enumerate(seats)
                      if (one[0].name, one[3]) == resumes), 0)
        return seats, start

    # Keep readable lines around a bad one. A file read error still leaves out the owner section.
    # Read before `calls`, which uses the last word's time.
    seats, start = None, 0
    try:
        with harness.strictly(check_lines=False):
            seats, start = conversations()
            words = done_check.owner_words(name, seats[start:])
        owner = "".join(theirs(text, shown, at) for at, text, shown, _ in words)
    except Exception:       # whatever its readers raise, the move hands on what it did before
        words, owner = [], ""
        if resumes and seats is None:   # a failed proof of the current id need not hide earlier ones
            with suppress(Exception):
                seats, start = conversations()
    # What its owner sent while it worked can wait in its harness's process, and ends with it: in
    # no conversation, though they saw it sent.  Where ak's own lines stood, it tells them again.
    with suppress(Exception):
        typed = {sent.get("text") for sent in notify.typed_since(name, 0)}
        owner += "".join(theirs(text, text, at,
                                f" · sent while {old_model} worked, which never read it")
                         for at, text in plugin.unread(record, record.get("cwd"), owned)
                         if text not in typed)
    # Whether they said any in the conversation it leaves, where an answer on a card is no turn
    # of `said`: told among the words read, as a read of its own could fail or find other ones.
    leaving = (plugin.name, owned) if plugin else None
    spoke = any((one[0].name, one[3]) == leaving for *_, one in words)
    before = []
    if start:
        for reader, then, cwd, conversation in seats[start:]:
            if (reader.name, conversation) == leaving:
                continue
            with suppress(Exception):       # one unreadable conversation leaves the others intact
                if lines := reader.said(then, cwd, conversation):
                    before.append(f"## Its conversation before that on {reader.name}\n\n"
                                  f"{turns(lines, reader.name)}")
    # The owner, 8 Dec 2026, wanting the new model given "all the relevant data required",
    # approved handing over, "for a cut turn, its commands and edits since the owner's last
    # message": what is done already, which `said` leaves out, for the turn to go on from
    # (`watch.MOVED_LINE`), each call as its harness recorded it.
    try:
        did = calls_told(calls(words[-1][0] if words else None)) if calls else ""
        did = f"## What it did since its owner last wrote\n\n{did}" if did else ""
    except Exception:       # whatever its reader raises, the move hands on the rest
        did = ""

    def part(head, read):       # what `read` gives under `head`, a line each, or nothing
        try:
            lines = read()
            text = "".join(f"{line}\n" for line in (f"{head}:", *lines, "")) if lines else ""
            text.encode()       # one the file cannot hold (a word in no UTF-8) stops no move
        except Exception:       # whatever its reader raises, the move hands on the rest
            return ""
        return text

    def one_line(value):        # a checkout or URL holding a line break stays on its entry's line
        text = str(value)
        text.encode()
        return repr(text) if len(f"{text}x".splitlines()) > 1 else text

    def run_line(run):          # a run's name, with its checkout and open PR where ak holds them
        state = run_record.read_state(run) or {}
        items = (run.name, state.get("worktree"), state.get("pr") or state.get("review_pr"))
        return " · ".join(one_line(item) for item in items if isinstance(item, str) and item)
    # The owner, 8 Dec 2026, of a seat moving to another provider: "Lets make sure how we do
    # this works to the best of the intended ability. That switching cross orch as providers we
    # are able to give the new all the relevant data required."  They approved handing over
    # "the state ak holds at that moment: plan, runs, wait, open question, its checkouts and
    # open PRs", as ak itself reads each: what stood at the move, to tell the new model where
    # to look, while `ak plan` and `ak run status` give the plan and runs as they are now.
    work = "".join((
        part("Its project", lambda: [one_line(plan.project_of(name))]),
        part("Its goal", lambda: [goal for goal in [plugin.goal(record)] if goal]),
        part("Open plan lines", lambda: plan.open_lines(name)),
        part("Runs not ended", lambda: [run_line(run) for run in transitions.seat_runs(name)]),
        part("Waiting on", lambda: [wait["on"] for wait in [watch.waiting_on(name)] if wait]),
        part("Asked its owner, unanswered", lambda: questions.pending(name))))
    work = f"## Where its work stood in ak\n\n{work}" if work else ""
    if said is None:
        where = plugin.transcript(record, record.get("cwd"), owned) if plugin else None
        told = (f"Its harness reads none of it back; its raw transcript is at {where}.\n\n"
                if where else "It cannot be read here.\n\n")
    elif not (before or said or stood or did or work or spoke):
        return None
    else:
        told = turns(said)
    # The owner, 8 Dec 2026, approved handing a moved seat, "in reading order: (1) your messages
    # and answers, word for word, complete; (2) the old program's own latest compaction summary
    # plus everything said since, which is exactly what the old model had in mind; (3) the state
    # ak holds at that moment ...; (4) for a cut turn, its commands and edits ...; the full
    # conversation stays attached for lookup."  The rulebook reads the file from its end, so this
    # block is stacked in reverse: conversation, calls, ak state, compaction, then owner's words.
    given = "".join(before) + f"## Its conversation on {old_model}\n\n{told}{did}{work}{stood}"
    if owner:
        owner = f"## What your owner said\n\n{owner}"
    # Replace lone surrogates from JSON escapes or non-UTF-8 paths once across every section so
    # the strict UTF-8 handover write never blocks a move.
    return tuple(text.encode("utf-8", "replace").decode("utf-8") for text in (given, owner))


def _switch_plan(cfg, name, model, providers, effort=None, in_place=None, told=None):
    """(note, account): why the seat cannot move to `model`, or "" and the login to use; given
    `effort`, its own model is judged as another would be, for the move at it.

    One computation for the refusal and the launch, so the menu's key path asks each
    login once: installed is read off the filesystem, the seat login off the kept or
    picked account, the order of accounts off the cache. The same provider keeps its login
    while it lists it (`config.lists`), and a move within it that `in_place` takes in the
    running harness asks none; another provider, or a login it lists no more, takes
    `listed_login`'s, judged by what it said. No answer withholds nothing, the way a turn goes
    ahead on an `auth` verb that said nothing; a no reads `<model>: <subscription> is signed
    out`, as every screen names the model and `c` the subscription, and offers no key.
    The adapter's own line goes to `told`, given: a plan asked before any move writes nothing.
    """
    def provider_of(current):
        try:
            return config.model(cfg, current)["provider"]
        except config.Error:
            return None

    try:
        record = config.load_session(cfg, name, required=False)
    except config.Error as exc:
        return str(exc), None
    if record is None:
        return f"session: {name} has no saved models", None
    if record["orchestrator"] == model and effort is None:
        return "", record.get("account")
    try:
        harness = config.model(cfg, model)["harness"]
    except config.Error as exc:
        return str(exc), None
    if not config.harness_present(harness):
        return f"{model}: {harness} is not installed", None
    old_provider = provider_of(record["orchestrator"])
    new_provider = config.model(cfg, model)["provider"]
    account = record.get("account")
    # No meter refuses it: the owner, 12 Nov 2026, "Regardless of remaining usage I want to be
    # able to switch model and effort of any role."  A seat moved onto a spent model reads out of
    # usage and goes on when it is back, as any seat does.
    if old_provider is not None and new_provider == old_provider and in_place is not None:
        said = in_place()
        if said is not None:
            return said, (None if said else account)
        try:
            record = config.load_session(cfg, name, required=False)
        except config.Error as exc:
            return str(exc), None
        if record is None:
            return f"session: {name} has no saved models", None
        old_provider, account = provider_of(record["orchestrator"]), record.get("account")
    if new_provider != old_provider or not config.lists(cfg, new_provider, account):
        account, (ok, why) = listed_login(cfg, model, providers)
    else:
        ok, why = harness_plugin(harness).seat_auth(account, new_provider)
    if ok is False:
        try:    # the adapter's line, whole, for whoever debugs it; the owner reads plain words
            if told:
                told(f"orch: {name} stays put, {model}'s seat login said no: {why}")
        except OSError:
            pass
        return (f"{config.model_name(cfg, model)}: "
                f"{config.account_label(cfg, new_provider, account)} is signed out"), None
    return "", account


def listed_login(cfg, model, providers):
    """(account, (ok, why)): the first login `model`'s provider lists whose seat login passes
    (`seat_auth`), in the seat's order (`account_order` of the readings `providers` holds),
    else the first of them, with what its harness said of it; None, and what it says of its
    one login, for a provider listing none."""
    entry = config.model(cfg, model)
    plugin = harness_plugin(entry["harness"])
    accounts = config.accounts(cfg, entry["provider"])
    order = account_order(cfg, model, providers.get(entry["provider"], {}).get("accounts")
                          or {}) if accounts else []
    first = None
    for account in [*order, *(a for a in accounts if a not in order)]:
        said = plugin.seat_auth(account, entry["provider"])
        if said[0] is True:
            return account, said
        first = first or (account, said)
    return first or (None, plugin.seat_auth(None, entry["provider"]))


def _one_line(exc):
    """The failure as the one line under the rows: no adapter stderr ever spans two, and one
    saying nothing names its kind, as "" says a move went."""
    return " ".join(str(exc).split()) or type(exc).__name__


def switch_lines(cfg, name, model, effort=None, pane_of=running_pane):
    """The lines owed to that seat's harness (`watch.owe_line`) in its launch's pane, which its
    prompt takes to run `model` at `effort`, else at the seat's own: `[switch]`'s `model` then
    `effort`, an effort of `none` typing none, and a step of effort on the model it runs only
    `effort` where that is a line of its own.  None where the move restarts the seat: another
    harness, another provider unless its harness keeps one login a provider (a login is the
    process's, and only such a harness launches every seat on the same: `config.one_login`),
    a login its provider lists no more (`config.lists`: its process runs signed out),
    that pane ended or gone, no `model` line, a model with no id of its own (`default`: its
    launch names none, so the harness picks), or a move its harness takes only from a launch
    (`switchable`).  `pane_of` is how to look its pane up: `running_panes` has many seats'."""
    record = config.session_records().get(name) or {}
    try:
        was, entry = config.model(cfg, record.get("orchestrator")), config.model(cfg, model)
    except config.Error:
        return None         # its model is gone: nothing says what runs in its pane
    block = config.manifest(entry["harness"]).get("switch") or {}
    pane = pane_of(name)        # none once it is gone, whatever other window lives on
    if (was["harness"] != entry["harness"]
            or was["provider"] != entry["provider"] and not config.one_login(entry["harness"])
            or not config.lists(cfg, was["provider"], record.get("account"))
            or "model" not in block or entry["model"] in ("", config.DEFAULT_MODEL)
            or not pane):
        return None
    at = effort or config.role_effort(config.at_efforts(cfg, record)["models"][model],
                                      "orchestrator")
    if not harness_plugin(entry["harness"]).switchable(entry["model"], at):
        return None
    keys = [key for key in ("model", "effort") if key in block and (key, at) != ("effort", "none")]
    if keys == ["model", "effort"] and was["model"] == entry["model"]:
        keys = ["effort"]   # a harness may save each `/model` as its default for new sessions
    return [{"line": block[key].format(model=entry["model"], effort=at), "switch": True,
             "pane": pane} for key in keys]


def withdrawn(refused):
    """What `refused` says of config.toml as it stands now, or why it will not load."""
    try:
        return refused(config.load()) if refused else ""
    except (config.Error, OSError) as exc:
        return _one_line(exc)


class Withdrawn(config.Error):
    """A move whose record `refused` refused to take (take_move): its line, said as it is."""


def take_move(cfg, name, model, effort, chosen, refused=None):
    """Seat `name`'s record taking a move onto `model`: the fields `chosen`, and `model`'s
    efforts as the move runs them, at `effort` where given (config.orchestrating_at), its
    entry's where the record holds none (config.own_efforts), in one hold of the record's lock
    that judges the move first (withdrawn), so no question, launch's making or wait for the
    lock hides a model another window took out or switched off: Withdrawn says so, nothing
    written.  Each model the seat runs is held at the efforts it runs at, so a config saved
    while the move waits moves none, and one the move gives back keeps them.  (before, after):
    its efforts as the seat ran them, None for one it ran not, and as written, for
    effort_back."""
    taken = []

    def take(data):
        if note := withdrawn(refused):
            raise Withdrawn(note)
        held = config.own_efforts(cfg["models"], name, data)
        moved = config.own_efforts(cfg["models"], name, {**held, "orchestrator": model})
        efforts = (moved.get("efforts") if effort is None
                   else config.orchestrating_at(cfg["models"], moved, model, effort))
        taken[:] = [(held.get("efforts") or {}).get(model), (efforts or {}).get(model)]
        return {**chosen, "efforts": efforts}
    config.update_session(name, take)
    return taken


def effort_back(cfg, name, model, before, after):
    """`model`'s efforts in that seat's record back at `before` from `after` (take_move), a
    move having failed, so an entry it gave the model goes and its config's apply again.  Where a
    step since changed them, it keeps its own and only the move's orchestrator effort goes back,
    to the one it ran at before; every other model stays as it stands."""
    def back(data):
        efforts = dict(data.get("efforts") or {})
        now = efforts.get(model)
        if now == after and before is None:
            efforts.pop(model, None)
        elif now == after:
            efforts[model] = before
        elif now and now.get("effort") == (after or {}).get("effort"):
            efforts[model] = {**now, "effort": (before or cfg["models"][model])["effort"]}
        return efforts
    config.change_efforts(name, back)


def switch_in_place(cfg, name, chosen, effort, refused=None):
    """Move that seat to the record fields `chosen` name -- its orchestrator, and the account
    of another provider -- at `effort` where given, by owing its harness the lines
    `switch_lines` gives (`watch.owe_line`), a turn its usage cut off told to go on after them,
    as is a seat moved to another model while ak asked how it goes on (`questions.stuck`), typed
    in behind it (`watch.move_behind`). Nothing restarts or cuts off a turn.
    The record takes the move first, those fields and the effort, put back where it or the
    lines cannot be written, so a refused move is left to make again; where the harness refused
    a line, `watch.follow_model` puts it back from what that harness last recorded of its model
    (its plugin's `running`), counting only a record dated after the move's last line went in.
    What to say under the rows, or ""; None
    where the seat, as it stands under its lock, must restart for the move, and what
    `refused` says as the record would take it (take_move) where it refuses it."""
    from . import notify, questions, watch   # here, not at the top: these import this module
    # Until `watch.follow_model` puts it back, the record names the model its harness refused
    # (1 Dec 2026: "model not changed" on a spent login).  The owner, 8 Dec 2026, left it so
    # ("Drop both"): six designs putting the record back at once failed review, each on timing
    # ak does not hold -- matching a reply to its line, a wait's end, two moves at once, and a
    # status render begun before the move landing after it.
    model = chosen["orchestrator"]
    try:    # in one hold, so no look follows the old model's last answer back meanwhile
        name = config.resolve_session(name)
        with notify.session_lock(name), watch.announcing(name):
            server = seat_socket(find(name))
            lines = switch_lines(cfg, name, model, effort, lambda seat: running_pane(seat, server))
            if not lines:
                return None
            record = config.session_records()[name]
            # Without `account` in `chosen`, no login was asked for another provider: a seat
            # another process moved onto one meanwhile falls back to `_switch_plan`.
            if ("account" not in chosen and config.model(cfg, record["orchestrator"])["provider"]
                    != config.model(cfg, model)["provider"]):
                return None
            # No line goes into a pane that draws a side chat (`watch.off_composer`): an owner's move
            # would wait there unsaid, the seat's row naming a model it does not run yet.
            # A screen tmux did not give, asked twice, may draw one, so it takes no move either.
            if refused is None:
                screens = (watch.screen_of(lines[0]["pane"], socket=server) for _ in range(2))
                screen = next((shown for shown in screens if shown is not None), None)
                if screen is None or watch.side_chat(config.model(cfg, model)["harness"], screen):
                    why = "its screen could not be read" if screen is None else "close its side chat first"
                    return f"{name} stays on {record['orchestrator']}: {why}"
            stuck = record["orchestrator"] != model and questions.stuck(name)
            if (watch.seat_read(name).get("usage_wait") or {}).get("continue"):
                lines.append({"line": watch.ACCOUNT_LINE})
            elif stuck:
                lines.append({"line": watch.CONTINUE_LINE})
            taken = []
            try:
                taken = take_move(cfg, name, model, effort, chosen, refused)
                # The wait ends in the lines' write: a wait left beside them is a turn
                # account recovery would continue again.
                watch.owe_line(name, None, *lines, usage_wait=None)
            except Withdrawn:
                raise       # nothing written, so nothing to put back
            except (config.Error, OSError):
                if taken:
                    effort_back(cfg, name, model, *taken)
                config.update_session(name, **{key: record.get(key) for key in chosen})
                raise
            if stuck:
                questions.unstuck(name)
    except Withdrawn as exc:
        return str(exc)
    except (config.Error, OSError) as exc:
        return f"session: {_one_line(exc)}"
    watch.move_behind(name)
    session = find(name)
    if session:
        watch.announce_state(session, cfg=cfg)     # its word now, its usage wait over
    return ""


def switch_orchestrator(cfg, name, model, providers=None, asked=None, effort=None, main=None,
                        still=None, resumes=None, stepped=False):
    """Move the open seat to another orchestrator at once, under the same name: inside its
    running harness where that takes lines for it (`switch_lines`), else by a restart.
    A session's orchestrator mark asks before an in-place move (menu.session_mark).

    The old harness process ends and the new one starts in the seat's directory: a live or
    exited pane is respawned, a seat tmux has lost is started again. The runs it launched
    are never stopped or re-parented -- the name is the same, so endings report to the new
    seat -- and its plan file stays. Where the new model runs in the same harness and that
    harness can resume the seat's conversation, the conversation goes on there, as a
    reopened seat's does, and a turn it was in, or one its usage cut off, is told to go
    on. Otherwise the record
    stays on the conversation the new launch owns, keeping the one it leaves (`left`), and the
    old harness's per-seat evidence goes with it. This is a new conversation under a saved
    name, so the watch state is reset the way a created seat's is, and what the old one said
    goes on the end of the file its rulebook ends naming (`handover`), before the launch
    writes it: nothing is typed for it.  A turn it was in, or died in, is told to go on, and
    what its old harness ran in the background is named, the line the new one opens on
    (`watch.relaunched`); neither where the owner closed the seat.
    What its owner has yet to answer stays on record, and between turns that line has the new
    model put it in its chat (`questions.reminder`); moved while ak asked how it goes on, it is
    told to go on.
    The record names the new model before the harness is up, so no redress draws the old
    one after it. Nothing on its screen refuses the move: the owner moving it knows what is
    there, and their unsent text goes on into the new composer (`watch.carry_draft`), or the
    move is refused where it cannot be kept.
    A refusal, and a restart whose harness never runs, leave the seat as they found it and
    say so in one line; a restart whose setup fails once its harness runs keeps the move and
    says so. What to say under the rows, or ""; None where `asked(kept)`, the owner's say on
    a move that passed every refusal -- `kept` whether its conversation goes on -- answered
    False, the seat left as it was.  Given `effort`, `model` runs its orchestrator at it, and the
    seat moves as a move does even on its own model; the record takes it as the launch does
    and gives it back where that launch fails, so it holds the effort the last launch ran at.
    The record drops the main a tick's move would take it back to (`back_to`,
    `watch.continue_with`) as it takes the move: the owner's pick is the main from then on.
    Given `main`, the tick's own move, it keeps that one to go back to and when it moved
    (`auto_moved_at`) instead; `stepped`, a step of the effort it runs `model` at, picks no
    main and keeps the one it has.  Given `still(pane, said)`, a restart's last look at the harness it
    replaces (`launch`'s), the move is made between turns or not at all: it goes on with no turn but
    one an earlier relaunch left owed (`watch.marked_line`) or its usage cut off, and a refusal
    ends it as a launch that failed.  Given `resumes`, the tick's move back onto the seat's main,
    a new conversation is instead the one it last left on that harness, where that harness opens
    it again (`Harness.reopens`) in the seat's directory and `opened` finds it. Its first prompt
    points to the lines this move handed over (`watch.REOPENED_LINE`). The tick types it where
    the harness takes no prompt at launch. A paused seat restarts without a first prompt and
    the tick types its line on play.
    """
    from . import watch   # here, not at the top: watch imports this module
    picked = {"orchestrator": model, **({"back_to": main, "auto_moved_at": time.time()}
                                        if main else {} if stepped else {"back_to": None})}
    taken = []    # `model`'s efforts as the move's own write found and wrote them (take_move)

    def given_back():
        """`model`'s efforts back as `taken` holds them, the launch having failed (effort_back)."""
        if taken:
            try:
                effort_back(cfg, name, model, *taken)
            except (config.Error, OSError):
                pass    # the note returned already says the restart failed

    providers = usage.collect(cfg) if providers is None else providers
    tried = []

    def within_provider():
        tried.append(switch_in_place(cfg, name, picked, effort))
        return tried[0]

    note, account = _switch_plan(cfg, name, model, providers, effort, in_place=within_provider,
                                 told=watch.note)
    if tried and tried[0] is not None:
        return tried[0]
    if note:
        return note
    name = config.resolve_session(name)    # a screen open across a rename has the old name
    record = dict(config.session_records().get(name) or {})
    if not record:      # stopped elsewhere while the login was asked
        return f"session: {name} has no saved models"
    old_model = record["orchestrator"]
    if old_model == model and effort is None:
        return ""
    # A seat moved to another provider makes the account it moved on its home, as does one
    # restarted off a login its provider lists no more (below).  Within its provider a running
    # process keeps the login it has, as its record holds it under the lock: a recovery made
    # since `_switch_plan` read it is not undone by a move in place.
    try:
        moved = config.model(cfg, model)["provider"] != config.model(cfg, old_model)["provider"]
    except config.Error:
        moved = True          # its model is gone: no provider to stay home on
    homed = {"account": account, "home_account": account} if moved else {}
    if not tried or moved:
        note = switch_in_place(cfg, name, {**picked, **homed}, effort)
        if note is not None:
            return note
    new_harness = config.model(cfg, model)["harness"]
    old_harness = seat_harness(record, cfg)
    owned = seat_conversation(record, old_harness) if old_harness else None
    kept = owned if old_harness == new_harness and resumable(record, cfg=cfg) else None
    # The owner, 8 Dec 2026, approved for a seat that continued on another provider's model: "on
    # the way back the main resumes its own original conversation" and "gets only what happened
    # on the fallback".  It stays in `left`, read once (`notify.conversations_of`).  The login is
    # not compared: a seat often returns on another login sharing conversations, so `opened`
    # decides below; else a fresh id keeps the old one distinct and carries any continuation line.
    was = next((was for was in reversed(record.get("left") or ())
                if was.get("harness") == new_harness), {}) if resumes else {}
    again = kept or (was.get("conversation") if harness_plugin(new_harness).reopens
                     and was.get("cwd") and was.get("cwd") == record.get("cwd") else None)
    if asked and not asked(bool(kept)):
        return None
    if not config.lists(cfg, config.model(cfg, model)["provider"], record.get("account")):
        homed = {"home_account": account}
    from . import notify, questions
    # the conversation it leaves stays the seat's, for its done check to read the owner's words
    # in (`notify.conversations_of`); a restart that fails puts every one of these back as the
    # move found them: a tick's move made while the owner was asked keeps its main (`back_to`)
    chosen = {**picked, "account": account, **homed,
              **({"left": notify.left(record, old_harness, owned)} if owned and not kept else {})}
    # The seat found and its screen read, the handover written, the owner's text lifted, the
    # harness respawned and any line it is owed marked in one hold of the seat's lock: the move
    # acts on the seat, its text and its turn as they are, not as they were before a rename away
    # and back, a keystroke or a turn's end meanwhile; nothing hands the text back to the harness
    # going or before that line; and the handover a failed move puts back is one no other move
    # of the seat wrote to since it was read.
    with notify.session_lock(name) as current:
        if current != name:     # its record was read under the name it had
            return f"{name} stays on {old_model}: it was renamed {current} meanwhile"
        # on the model it has now: another move can have been made while its owner was asked
        with look.aside():
            stays = f"{name} stays on {(config.session_records().get(name) or record)['orchestrator']}"
        # Its screen and hooks as they are now: a recorded reading can be a prompt or a draft
        # behind. Read, kept and respawned at one pane, its harness's, whichever window the owner
        # selects.
        session = find(name)
        if session:
            session = dict(session, pane=harness_pane(name, seat_socket(session)))
            if not session["pane"]:
                return f"{stays}: tmux named no pane of it"
        pane = (watch.pane_capture(session)
                if session and not any(session.get(key) for key in CLOSED) else "")
        if still is None and (why := side_chat_kept(name, pane, session)):     # ak's own move judges it itself
            return f"{stays}: {why}"
        # asking what the seat kept back for its turn's end, as a typer does, before the harness
        # it restarts can open another turn
        live = (watch.look_at(session, cfg=cfg, pane=pane, held=True)[1]
                if pane and pane.strip() else {})
        closed = watch.seat_ended_by_owner(name)
        if not (live or closed) and old_harness:    # its process gone: what that cut off
            live = watch.last_look(name, old_harness) or {}
        waited = watch.seat_read(name).get("usage_wait")
        # another model, or a new conversation at another effort, is told to go on where ak asked how
        goes_on = not kept or old_model != model
        # what its owner has yet to answer
        asks = " ".join(questions.reminder(
            name, "", questions.own(questions.pending(name))).split())
        # A pending line belongs to the conversation. Reading a handover between turns
        # leaves nothing for another conversation to continue.
        # The background work it names ended with its harness: no turn, and owed wherever it goes.
        pending, names, kinds = (watch.marked_line(name) or "").partition(
            watch.HELD_LINE.partition("{}")[0])
        pending = pending.rstrip()
        cut = (pending and pending != asks and not pending.endswith(watch.REOPENED_READ)
               or (waited or {}).get("continue") or goes_on and questions.stuck(name)
               or not still and (watch._turn_in_flight(old_harness or new_harness, live)[0]
                                 or live.get("state") == "asking" and not asks))
        if kept:
            line = pending or (watch.MIDTURN_LINE if cut else None)
        else:
            line = watch.MOVED_LINE if cut else None
        # The owner, 27 Oct 2026: background work is never lost silently (`watch.cut_off`). What
        # its harness still runs ends here: a move names it, a watch too, as a new login does
        work = [] if closed else watch.holding(
            cfg, name, watch.hook_facts(name), old_harness, record)
        ended = " ".join(filter(None, (
            names + kinds, work and watch.HELD_LINE.format(", ".join(work)))))
        line = " ".join(filter(None, (line, ended))) or None
        handed = config.seat_file("handover", name)
        try:
            before = handed.read_bytes()
        except FileNotFoundError:
            before = None
        try:
            ran_in = Path(record.get("cwd") or (session or {}).get("path") or "")
            # read once: whether it resumes the one it left decides its launch and its handover
            resumed = not kept and again and opened(new_harness, ran_in, again, account)
            # The frozen look must compare against the very conversation the handover holds.
            plugin = harness_plugin(old_harness) if old_harness else None
            read = []     # its calls as its handover holds them, and since when

            def calls(after):
                read[:] = after, plugin.calls(record, record.get("cwd"), owned, after)
                return read[1]
            with one_read():
                said = (plugin.said(record, record.get("cwd"), owned)
                        if owned and (not kept or still and cut) else None)
                parts = None if kept else handover(
                    name, record, old_model, plugin, owned, said, calls if line and owned else None,
                    (new_harness, again) if resumed else None)
            given = "".join(parts or ())
            if given:
                replace_file(handed, (before or b"") + given.encode())
            # they stand on the old screen: between turns, it opens on putting them on its own
            if asks and not (kept or cut):
                line = " ".join(filter(None, (asks, line)))
            cwd = ran_in if ran_in.is_dir() else seat_cwd()
            at = time.time()
            held = config.at_efforts(cfg, record if effort is None   # at the seat's own efforts
                                     else {"efforts": config.orchestrating_at(
                                         cfg["models"], record, model, effort)})
            opens_on = line
            if resumed and given:
                above = (before or b"").count(b"\n")
                opens_on = watch.REOPENED_LINE.format(
                    old_model, handed, above + 1, above + given.count("\n"),
                    watch.REOPENED_CUT if cut else watch.REOPENED_READ)
                opens_on = " ".join(filter(None, (opens_on, ended)))
                if line or not takes_line(new_harness):
                    line = opens_on
            paused = config.paused(name)
            if paused:
                line, opens_on = opens_on, None
            if kept:
                (cmd, opens_on, resumed), conversation = resume_command(
                    held, model, kept, ran_in, seat=name, account=account, line=opens_on), kept
            elif resumed:
                conversation = again
                with for_seat(name):
                    cmd = command(held, model, again, account=account, line=opens_on, cwd=cwd,
                                  rulebook=write_rulebook(name, {**record, **chosen}))
            else:
                cmd, conversation = fresh_command(held, model, seat=name, account=account,
                                                  line=opens_on, cwd=cwd, new={**record, **chosen})
            if resumed:
                cmd = login_move(cmd, new_harness, record if kept else was, account, opens_on)
        except (config.Error, OSError) as exc:
            unhanded(handed, before)
            return _one_line(exc)
        # A tick's move leaves the field untouched for its frozen look (`still`).
        if not still and pane != "":
            # its screen read again, once for both: a side chat, a paste or a picker can have come since
            runs = running_harness(name, session)
            pane = watch.pane_text(session)
            why = ("close its side chat first" if runs and watch.side_chat(runs, pane)
                   else "" if watch.carry_draft(session, runs, pane, new_harness, cfg)
                   else "answer its question first" if live.get("state") == "asking"   # it hides the field
                   else "the text in its input field could not be kept")
            if why:
                unhanded(handed, before)
                return f"{stays}: {why}"
        # Under what every redress and look reads the record under, till the new harness is up: a
        # look before it would follow the old model's last answer back (watch.follow_model).
        with watch.announcing(name):
            found = config.session_records().get(name) or {}
            skipped = questions.dismissed(
                name, watch.questions_kept(watch.seat_read(name).get("unasked")))
            try:
                taken[:] = take_move(cfg, name, model, effort, chosen)
            except OSError as exc:
                given_back()
                unhanded(handed, before)
                return f"session: {_one_line(exc)}"
            note, up = "", []   # `up` holds True once the new harness runs, on the move
            try:
                launch(name, model, cwd, cmd, conversation, session, line=opens_on,
                       started=lambda: up.append(True),
                       still=still and (lambda pane: still(pane, said if cut else None)))
                failed = False
            except (config.Error, OSError) as exc:
                note, failed = _one_line(exc), not up
                if failed:
                    given_back()
                    unhanded(handed, before)
                    try:    # in the hold that read `found`, so a move made after it is not undone
                        config.update_session(name, **{key: found.get(key) for key in chosen})
                    except (config.Error, OSError, ValueError):
                        pass    # the note below already says the restart failed
        if given and read and not (resumed or failed):
            # Its turn went on while all that was read, 3 to 18 s for 18 seats on 23 Dec 2026.  Its
            # harness ended, what it did by then is whole: added within a second or so, as the new
            # one starts and before a tick types its line, ahead of its owner's words, as its
            # rulebook calls all after those theirs.  None to a conversation reopened, told its
            # lines already: only a tick reopens one, on a seat out of usage or between turns.
            with suppress(Exception):       # whatever its reader raises, the move stands
                (after, held), (told, owner) = read, parts
                made = calls(after)
                # from the first that differs: one still being written then reads whole now
                same = next((at for at, (was, now) in enumerate(zip(held, made)) if was != now),
                            len(held))
                if late := calls_told(made[same:]):
                    replace_file(handed, (before or b"") + (
                        f"{told}## What it did while this was written\n\n{late}{owner}"
                    ).encode("utf-8", "replace"))
        if line and not failed:
            watch.relaunched(name, new_harness, line, at, launched=False if paused else None,
                             tick=not paused)
        if not failed:      # while the lock is the switch's: past it the text's return may
            questions.moved(name, skipped, bool(kept))      # hold it a while
            if goes_on:
                questions.unstuck(name)
    if failed:
        return note
    if not kept:
        if plugin:
            plugin.forget(record)
        watch.forget(name, acknowledge=False)    # no latch of the old conversation survives it
    return note


def unhanded(path, before):
    """Put back the handover a move that failed wrote over: the seat stays where it was."""
    try:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            replace_file(path, before)
    except OSError:
        pass       # its rulebook is rewritten on the next launch from whatever is there


def worker_names(cfg, raw):
    names = [part.strip() for part in raw.split(",")]
    if not names or any(not name for name in names):
        raise config.Error("--workers needs a comma-separated list of model names")
    for name in names:
        config.model(cfg, name)
    if len(set(names)) != len(names):
        raise config.Error("--workers contains duplicate model names")
    return names


def select(cfg, providers, forced=None, forced_workers=None, prompting=True):
    """(orchestrator, reason, workers), off flags or line prompts; create inherits default
    reviewers.  The new row picks its models on `c`'s screen (`menu.born_models`)."""
    default, default_reason = choose(cfg, providers)
    if forced:
        config.model(cfg, forced)
        model, reason = forced, "--model"
    elif prompting:
        model = prompt_orchestrator(cfg, default, providers, default_reason)
        if model is BACK:
            return BACK
        reason = default_reason if model == default else "selected"
    else:
        model, reason = default, default_reason
    if forced_workers is not None:
        workers = worker_names(cfg, forced_workers)
    elif prompting:
        workers = prompt_workers(cfg)
        if workers is BACK:
            return BACK
    else:
        workers = list(cfg["defaults"]["workers"])
    return model, reason, workers


def opening_account(cfg, model, providers, prompting):
    """The account a new seat of `model` opens on: the first in `account_order` whose seat
    login passes, and None for a provider that lists no accounts."""
    provider = config.model(cfg, model)["provider"]
    accounts = config.accounts(cfg, provider)
    if not accounts:
        return None
    order = account_order(cfg, model, providers.get(provider, {}).get("accounts") or {})
    harness = harness_plugin(config.model(cfg, model)["harness"])
    account = next((a for a in [*order, *(a for a in accounts if a not in order)]
                    if harness.seat_auth(a, provider)[0] is True), None)
    if account is None and prompting and config.DEFAULT_ACCOUNT in accounts:
        account = config.DEFAULT_ACCOUNT   # an owner can open the usual login to sign in
    if account is None:
        raise config.Error(f"{provider}: no account has a working seat login")
    return account


def create(cfg, name, cwd, forced=None, forced_workers=None, prompting=True, dry_run=False,
           selection=None, repo=None, unnamed=False, taken=None, give=lambda: None):
    """Select the models, record them, start the seat detached.  The TUI command it runs.
    `taken` is the names its caller listed for the name question (`taken_names`), which spares
    listing them again; tmux is still asked whether it holds the name now.  `selection` is
    (providers, (orchestrator, reason, workers[, reviewers[, efforts]])), efforts as a record
    holds them, the orchestrator launched at its own.  `give` gives back the terminal a caller
    holds, called before a harness with no tmux takes this terminal in its place."""
    name = session_name(name)
    refuse_name(name, taken)
    if selection is None:
        providers = usage.collect(cfg)
        selected = select(cfg, providers, forced, forced_workers, prompting)
        if selected is BACK:
            return None
        selection = providers, selected
    providers, selected = selection
    model, reason, workers = selected[:3]
    account = refuse_start(cfg, model, providers, prompting)
    # where and when, because that is what opens the seat again once tmux has lost it -- and the
    # conversation it owns, written down before it starts wherever its harness can be told one.
    # Not for a dry run: a record of a seat nothing opened is one the next `ak orch` resumes.
    extra = {"cwd": str(cwd), "repo": str(repo) if repo else None, "created": time.time(),
             "account": account, "home_account": account}
    extra.update(zip(("reviewers", "efforts"), selected[3:]))
    if "efforts" not in extra:      # chosen on no screen, so none was shown
        extra.update(drawn_effort(cfg, model))
    saved = unnamed and not dry_run
    if saved:
        # The adapter writes the rulebook while building its command, before the seat starts.
        extra["unnamed"] = True
        config.save_session(cfg, name, model, workers, extra)
    elif not dry_run:
        config.update_session(name, unnamed=None)
    try:
        # the record it is saved as once it opens, where none is saved yet: its project and its
        # marks, never those of a seat before it under its name
        new = None if saved else config.new_session(cfg, name, model, workers, extra)
        with scratch(dry_run):
            cmd, conversation = fresh_command(config.at_efforts(cfg, extra), model, seat=name,
                                              account=account, cwd=cwd, new=new)
    except Exception:
        if saved:
            config.discard_session(name, extra["created"])
        raise
    if not dry_run:
        if conversation:
            extra["conversation"] = conversation
            extra["id_source"] = LAUNCHER
        config.remember_defaults(config.save_session(cfg, name, model, workers, extra))
    # a name may be used again once its seat is gone, and this seat has said nothing yet: the
    # last message of the one before it is not this one's state, nor is its plan, and a
    # question it left standing on Discord is closed rather than dropped with its card -- by a
    # start, never by a preview of one
    if not dry_run:
        from . import notify
        notify.forget_card(name)
        config.notify_path(name).unlink(missing_ok=True)
        with notify.name_lock(name):     # wait for any receipt already being written by done_check.keep
            plan.forget(name)
    if dry_run:
        print(f"orch: {model} ({reason})")
        print(f"session {name} in {cwd} (new)")
        print(f"workers {' '.join(workers)}")
        # before printing the tmux command, check infocmp "$TERM" the same way starting or
        # attaching would: an unknown type is exported as xterm-256color for the tmux command
        note = fix_term()
        if note:
            print(f"TERM=xterm-256color {shlex.join(cmd)}")
        else:
            print(shlex.join(cmd))
        return cmd
    from . import watch
    watch.forget(name)       # this is a new conversation, including when reusing a saved name
    if shutil.which("tmux") is None:
        # no tmux to outlive the connection: the seat is this terminal and ends with it, so
        # there is no record to keep and nothing to come back to
        os.environ[config.SESSION_ENV] = name
        give()
        try:
            os.execvp(cmd[0], cmd)
        except OSError as exc:
            raise config.Error(f"cannot exec {cmd[0]}: {exc}")
    launch(name, model, cwd, cmd, conversation)
    return cmd


def ensure(cfg, name, log=print, saved=False, roles=None, repo=None):
    """The seat by that name, started with the default selection if it is not running.

    For a caller with no terminal and nobody to ask -- `ak watch`, from cron -- so nothing here
    prompts, and the seat's cwd is where the checkouts are.  A name that was renamed leads to
    the seat it became, rather than to a second seat under a name that is already spoken for.

    `saved` is for a seat that was somebody's and whose process is gone: it comes back the way
    its number in the menu opens it -- on the conversation its record holds, in its own pane
    where tmux still has one -- and fresh only where nothing was recorded, never on this
    function's own selection.  The answer is then resume's: "resumed", "fresh", or False for a
    seat that is live; a seat with neither a pane nor a record is an error, not a new seat.

    `roles` (`orchestrator`, `workers`, `reviewers`, the weekly audit's setting) is a fresh
    seat's selection in place of the default one, recorded as a seat's own and remembered as
    nobody's default; `repo` is the project it is filed under.
    """
    name = config.resolve_session(name)
    if saved:
        session = find(name)
        if session and not session.get("exited"):
            return False
        if not session and not records().get(name):
            raise config.Error(f"no session {name!r} to reopen and no record of one")
        return resume(cfg, name, log=log, hand_over=False)
    if find(name):
        return False
    refuse_held(name)
    providers = usage.collect(cfg)
    if roles:
        model, reason, workers = roles["orchestrator"], "its setting", list(roles["workers"])
        cfg = {**cfg, "defaults": roles}
    else:
        model, reason, workers = select(cfg, providers, prompting=False)
    # The usual login when none answers, as this seat always opened: it has a question to take.
    account = refuse_start(cfg, model, providers, True)
    extra = {"cwd": str(seat_cwd()), "repo": str(repo) if repo else None, "created": time.time(),
             "account": account, "home_account": account, **drawn_effort(cfg, model)}
    cmd, conversation = fresh_command(config.at_efforts(cfg, extra), model, seat=name,
                                      account=account, cwd=seat_cwd(),
                                      new=config.new_session(cfg, name, model, workers, extra))
    if conversation:
        extra["conversation"] = conversation
        extra["id_source"] = LAUNCHER
    recorded = config.save_session(cfg, name, model, workers, extra)
    if not roles:
        config.remember_defaults(recorded)
    from . import notify, watch
    with notify.name_lock(name):
        plan.forget(name)
    watch.forget(name, acknowledge=False)  # cron may reset a latch, never answer a question
    launch(name, model, seat_cwd(), cmd, conversation)
    log(f"orch: started {name} on {model} ({reason})")
    return True


def cmd_ended(argv):
    """`pane-died`'s (`hook_options`): a seat whose harness ended without ak ending it, at
    WHEN by tmux's clock, comes back in its pane, as its number opens it (`reopen`).

    Decided and done under the lock `cmd_stop` decides under, so a stop finds it back or this
    finds it closed.  It is left as it is with no record, closed by the owner, live again or
    gone, or ended inside its warm-up, so a harness that cannot start never loops.  A launch
    under way writes its moment under the seat's lock: it is read under that lock too.
    One left to its owner is left as it is too (`watch.left_closed`).
    """
    if len(argv) != 2:
        raise config.Error("usage: ak orch ended NAME WHEN")
    from . import notify, watch   # here, not at the top: both import this module
    name, died = argv[0], float(argv[1])
    cfg = config.load()
    with watch.state_lock():
        if name not in config.session_records():
            return 0        # no seat of ak's: nothing of it to lock
        live_sync.touch_seats_moved()   # its pane died: exited on every screen, until a reopen
        with notify.session_lock(name) as name:
            record = config.session_records().get(name)
        session = find(name)
        if (not record or watch.seat_closed_by_owner(name) or not (session and session["exited"])
                or died - (record.get("launched") or 0) < watch.INBOX_WARMUP
                or watch.left_closed(cfg, name)):
            return 0
        reopen(cfg, name)
    return 0


def main(argv):
    if command_help.show("orch", argv):
        return 0
    if argv[:1] == ["list"]:
        return cmd_list(argv[1:])
    if argv[:1] == ["why"]:
        return cmd_why(argv[1:])
    if argv[:1] == ["stop"]:
        return cmd_stop([config.typed_session(name) for name in argv[1:]])
    if argv[:1] == ["ended"]:
        return cmd_ended(argv[1:])
    if argv[:1] == ["front"]:
        from . import front, seat_switch   # here, not at the top: both import this module
        front.once()
        seat_switch.keep()
        return 0
    if argv[:1] == ["press"]:
        from . import statusbar   # here, not at the top: it imports this module
        statusbar.press(*argv[1:])
        return 0
    if argv[:1] == ["box"]:
        from . import menu   # here, not at the top: it imports this module
        return menu.box(*argv[1:])
    if argv[:1] == ["rename"]:
        return cmd_rename(argv[1:])
    if argv[:1] == ["project"]:
        return cmd_project(argv[1:])
    if argv[:1] == ["rules"]:
        return cmd_rules(argv[1:])
    if argv[:1] == ["pair"]:
        return cmd_pair(argv[1:])
    if argv[:1] == ["check"]:
        from . import done_check   # here, not at the top: it reaches this module through notify
        return done_check.main(argv[1:])
    if argv[:1] == ["look"]:
        from . import done_check
        return done_check.look(argv[1:])
    name, forced, forced_workers, dry_run = parse(argv)
    # A client's seats are on its home, and a standby's records of them are a copy of that
    # home's: on 22 Nov 2026 a standby opened its home's 21 seats a second time.  Refused here,
    # a dry run too, before this command reads or writes anything of a seat.
    if alias := config.server_alias():
        from . import machines
        who = machines.label(alias)
        raise config.Error(f"this machine is a client of {who} and opens no seat: its seats are on {who}")
    cfg = config.load()
    if name:
        session = find(name)
        if session and not session.get("exited"):
            print(f"orch: attaching to {name} in {session['path']} "
                  f"({age(session['created'])} old)")
            return 0 if dry_run else attach(name)
        record = records().get(name)
        if session or record:
            # the seat is not gone, only its process -- or the seat is gone and its record is
            # not.  Either way it is opened again as what it was, on the conversation it was
            # launched with where it was given one, and fresh where it was not.
            if not (forced or forced_workers):
                return resume(cfg, name, dry_run=dry_run)
            # Naming a model or a worker list asks for a new seat, which takes no closed one's
            # name, as the menu's n does not: until 24 Dec 2026 it opened in a closed one's
            # place, whose plan and past were gone without a word.
            if name in taken_names():
                raise config.Error(f"{name} is a closed session, and --model and --workers are for a "
                                   f"new one: `ak orch {name}` opens it with its plan and its past, "
                                   f"and once it is open the menu changes its models")
    if not dry_run and not (typed_here() and not config.current_session()):
        # An agent's guessed `ak orch help` or `ak orch roles` once opened a real seat, which
        # sat in the owner's list as "needs you": only a person opens a seat.  A terminal a seat
        # made is not a person's: one gave its `ak orch` a pty through a tmux session of its own
        # and opened a seat it could then neither type into nor close (25 Oct 2026).  The menu's
        # n opens through `create`, never here.
        seat = f"no seat named {name}" if name else "no seat name given"
        how = ("a seat opens no seat: only the owner does, with the menu's n" if typed_here()
               else "a new seat opens only from a terminal (the menu's n, or `ak orch NAME` "
                    "typed there)")
        raise config.Error(f"{seat}; {how}\n{USAGE}")
    if forced is not None and forced_workers is None:
        # Reject invalid flags before asking any interactive question.
        providers = usage.collect(cfg)
        select(cfg, providers, forced, prompting=False)
    elif forced_workers is not None and forced is None:
        # A worker flag skips that question, but the orchestrator still needs to be chosen.
        providers = usage.collect(cfg)
        worker_names(cfg, forced_workers)
    cwd = Path.cwd()
    repo = cwd_project(cwd)
    unnamed, taken = False, None
    if not name:
        taken = taken_names()
        name = ask_name(taken, auto=True)
        if name is BACK:
            return 0
        unnamed = name is None
        if unnamed:
            taken = taken_names()       # its name is chosen now: the question may have waited
            name = character_name(taken)
    # A direct shell invocation keeps its working directory when no project is chosen.
    # The menu's n deliberately starts unassigned seats in ~/code instead.
    result = create(cfg, name, repo or cwd, forced, forced_workers, True, dry_run,
                    repo=repo, unnamed=unnamed, taken=taken)
    if result is None:
        return 0
    return 0 if dry_run else attach(name)
