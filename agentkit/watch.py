"""`ak watch`: other people's PRs and this machine's stalled seats, every three minutes from cron.

For every checkout under ~/code whose GitHub repo this account owns, each open PR by somebody
else with access to it that agentkit has not reviewed at its current head gets a review-only run
(`ak run --review-pr <url> --bg`).  That run posts its verdict as a GitHub review and, on PASS with green
checks, hands the question to the `inbox` seat -- started here if it is not running -- and pings
the user with `ak notify needs`.  The orchestrator in that seat merges on yes.

The other direction too: this account's open PRs on repos it does not own -- the ones a run
without push rights opened from a fork and left `waiting for the maintainer`, and the ones the
user opened by hand -- are followed here.  What the maintainer decided is left on the run,
where `ak run status` and the menu show it, and typed into the seat that opened it while
that seat is live.  Never Discord: the user's own PR moving is neither an orchestrator
needing them nor a job finishing, and those two are all Discord ever hears.

Every tick also looks at the seats themselves: a pane showing its harness's own words for a
stall is typed back into motion, which is what makes a night's work survive an API error nobody
was there to answer.  See the babysitter's own block below.  And merged agentkit goes live here,
working sessions or not: see `update.go_live`; so does a harness's newer release, upgraded in
the background through `ak update`'s gates: see `update.keep_current`.

What was reviewed, what was said and which seat is stuck is kept in ~/.agentkit/state/watch.json,
so a tick never launches the same review twice and never says the same thing twice.  A launched
review counts only once its run has posted; one that died is retried with recoverable backoff.
`--dry-run` lists what a tick would do and does none of it, under a line saying whether a real
tick is running right now and how big the log it writes has grown.
"""

from contextlib import ExitStack, contextmanager, nullcontext, redirect_stdout, suppress
import base64
import codecs
import fcntl
import functools
import hashlib
import io
import itertools
import json
import math
import mmap
import os
import re
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from . import (activity, aside_editor, box, browser, change_rules, command_help, config, front, gitcall,
               hand_back, handback, history, host, lease, login_refusals, logins, look,
               machine_turn, notify, orch, owner, parsed, pause, questions, release_history,
               role_choices, seat_pass, seat_switch, seat_tokens, staffing,
               standby, statusbar, step_down, transitions, turns, update, usage, versions, worker)
from . import record as run_record
from . import terminal as terminal_mod
from .harness import (LIMITED, SAFETY_REFUSAL, SPENT, _plugins, entries, input_receipt,
                      load as harness_load, says, strictly)
from .host import boot_id     # `watch.boot_id`, which tests stand in for to play a reboot
from .lifecycle import (LIVE, WATCH, facts as hook_facts, held_work, may_ask as hook_may_ask,
                        state as hook_state)

INBOX_WARMUP = 10       # seconds a seat just started gets before it is typed into; `continue_turns`
                        # waits at most this long, going on once its prompt holds empty for SENT_POLL
# ... and, apart, at most this long while its pane reads blank, after which the wait ends and the
# line is left to a later tick.  Measured 8 Dec 2026 on installed ak with a real harness in a
# sealed box, load 70 to 87 on 18 processors: a seat on an added subscription restarted on another
# model drew its first screen 10.3 and 16.0 s after its relaunch was back (2 of 3 runs), and a
# seat moved to a login with room its input field 10.7 to 19.6 s after (6 of 17), each typed
# nothing until the next tick, minutes later; in the other 11 it was drawn within ten seconds and
# typed 0.6 to 1.4 s after.  The owner, 19 Nov 2026: "Obvisouly the account
# should switch if another has usage remaining. This should happen as fast as possible."; of
# every harness, 26 Nov 2026: "All should work the same way with ak."
BLANK_WAIT = 60
# what a seat reopened after its process died mid-turn is told, in a run's mid-turn words
MIDTURN_LINE = ("Your process was ended, not by you, in the middle of a turn. "
                "Continue that turn and finish it; do not start over.")
# ... and one reopened while it asked the owner: its harness marks the open question interrupted
ASKED_LINE = ("Your process was ended, not by you, while your question to the owner was still "
              "open. Ask it again.")
# ... and one whose turn its usage or its login's end cut off, on an account that can go on
ACCOUNT_LINE = ("Your turn was cut off when its usage ran out or its login ended, and it can go on now. "
                "Continue that turn and finish it; do not start over.")
# ... as typed until 1 January 2027: one an upgrade finds in a composer still gets its Enter
OLD_ACCOUNT_LINE = ("Your turn was cut off when its usage ran out, and there is usage again. "
                    "Continue that turn and finish it; do not start over.")
# ... and, after any of these or alone, one whose background work went with its process
HELD_LINE = ("Your process was ended, not by you, while it held background work: {}. Resume "
             "what can be resumed and start the rest again.")
# ... and one moved mid-turn to a model of another harness: its rulebook hands the turn on
MOVED_LINE = ("This seat moved to you in the middle of a turn. Continue that turn from where "
              "the conversation your instructions point you to leaves it; do not start over.")
# ... and one moved back onto the conversation it left, which trusts its own history: told only by
# its rules, it answered (11 Dec 2026) that it was never given what was said while it was closed
REOPENED_LINE = ("This conversation was closed while its seat ran on {}. What happened there is in "
                 "{}, lines {} to {}: read all of those lines now. Then {}")
REOPENED_CUT = "continue the turn cut off there from where they leave it; do not start over."
REOPENED_READ = "answer only that you have read them."
CONTINUE_LINE = "continue"
# ... and one its provider's safety check cut off, in its owner's words of 21 Dec 2026
SAFETY_LINE = "continue where you left off"
# ... which must not pass for their answer while a question of the seat's own is open
STILL_ASKED = " (This does not answer your question to the owner, which is still open.)"
# what its owner is told where ak is not to go on with it (`safety_held`)
SAFETY_OFF = " is paused by its provider's safety check"
# what a line handed to a seat right after a refused turn ends on (`refused_too`)
REFUSED_TOO = " (Then go on with the turn that was cut off before this and finish it; do not start over.)"
MIDTURN_TRIES = 3       # passes that may type it before a seat is left at its prompt
MARKER = "agentkit review of"
RETRY_BACKOFF = (600, 1800, 3600)  # after that, hourly; a head is never abandoned
KEY_GAP = 0.5           # text and Enter go separately: a return in the same read as the text
                        # is absorbed by the TUI, leaving the line unsent; measured on Codex
                        # 0.153.4 and Muse 1.2.1, 0.10 s still lost it and 0.15 s did not
SENT_WAIT = 5.0         # how long a typed line gets to show whole in its composer, and to leave it
SENT_POLL = 0.5         # ... polling the pane this often for its absence
UNSEEN_FOR = 300        # a ceiling: an owed line given no Enter of its teller's and no yes, its
                        # composer read empty this long after it went in, is typed again; a
                        # harness drawing a line it read later than this has it twice
DISMISS_WAIT = 5.0      # how long a screen a rule's `answer` went to has to leave (`dismiss`): past
                        # it, the screen stands
MAIN_ACTIVITY_WAIT = 0.5  # cap what a look asks a seat's own server so menu draws stay responsive
MOVE_STANDS = 3 * SENT_WAIT     # a move's lines unchanged this long are the tick's: a harness
                        # drew what it asks up to 4 s after the line, at a load of 68 on 18 cores
                        # (11 Nov 2026)
RESUME_EVERY = 600      # seconds between resume attempts for one exhausted run: a start that
                        # failed -- and a launch already on its way -- is retried at most this often
DEAD_BACKOFF = 600      # a loop that dies again this soon after its resume waits this long
DEAD_WINDOW = 3600      # a third death inside this parks the run and tells the seat once
# What gh says when the credentials are the problem rather than the network: gh's own advice
# when there is no login at all, and the API's own words when the token is rejected.  A
# timeout, an unreachable api.github.com or a reply that was not JSON says none of these, and
# none of those is a login for the user to go and fix.  Neither is a 403, which is what a
# rate limit answers with credentials that are perfectly good; only 401 is about the login.
LOGGED_OUT = re.compile(r"gh auth login|not logged in|bad credentials|HTTP 401", re.I)
# the ticks a wait may stand on a fact nobody can read before it ends, said
UNREAD_TICKS = 3
# What `ak wait` waits on (`wait_fact`): a pull request, run or job, or, for someone outside ak
# (a store reviewing a listing), a date the seat names (owner, 17 Nov 2026)
WAIT_KINDS = ("pr", "run", "job", "until")
# an `ak wait until` DATE, in the host's time
DATES = ("%Y-%m-%d", "%Y-%m-%d %H:%M")


def ask_inbox(cfg, question, url, sha, log, asked=False, typed=lambda: None):
    """Put the question to the inbox seat, and then to the user.  0 once both have it.

    The merge the seat is told to run is pinned to the commit that was reviewed: gh refuses
    `--match-head-commit` when the author has pushed since, so a yes can never merge code the
    reviewer never saw.  The user is pinged only after the seat took the question: their yes
    goes to a seat that knows what it is for.  `typed` is told when it did, and `asked` says
    an earlier try's did, so a retry of a failed ping never types the question twice.
    """
    # the seat by the name it goes by now: renamed once, `inbox` is a pointer at it, and the
    # question, the keys and the ping all have to land on the seat and not on the old name
    name = config.resolve_session(config.inbox())
    if asked:
        return notify.shaped("needs", question, session=name, event_id=f"inbox:{url}:{sha}")
    if orch.ensure(cfg, name, log):
        time.sleep(INBOX_WARMUP)     # the TUI has to be listening before it is typed into
    line = (f"{question} -- {url} at {sha[:12]}, reviewed by agentkit. The user was pinged with "
            "`ak notify needs`; wait for their yes or no here. On yes run `gh pr merge " + url
            + f" --squash --delete-branch --match-head-commit {sha}` -- it refuses if the author "
            "has pushed since the review, and then the PR needs a new review, not a merge; on no "
            "leave the PR as it is and say so.")
    # The harness pane ak launched, on whichever server holds the seat (for a legacy one, not
    # agentkit's own); where none is named, `=name:` falls back to its current pane.
    session = _harness_session(orch.find(name) or {"name": name})
    try:
        harness, _ = seat_model(cfg, name)
    except (config.Error, OSError):
        harness = None

    composed = []
    # an earlier try's Enter failed and left this very question in the composer: only its
    # Enter is owed, and that draft is ours, not one the question would be typed onto
    ours = re.sub(r"\s+", "", line)
    stuck = composer_draft(harness, pane_text(session)) == ours

    def veto(held):
        # Under the seat lock the other senders type under, held back by an owner question as
        # recovery nudges are -- except for an earlier PR's merge question, which is ours.  The
        # screen is read once, before typing: text already in the composer, or a dialog, would
        # go out with the question as one garbled prompt, and after typing the composer holds
        # the question.
        notice = notify.last(held)
        if holds_typing(held) and not str(notice.get("source") or "").startswith("inbox:"):
            return True
        if composed:
            return False
        composed.append(True)
        pane = pane_text(session)
        state, draft = _decided_state(held, harness, pane), composer_draft(harness, pane)
        if stuck:
            return state == "asking" or draft != ours
        return state in ("draft", "asking") or bool(draft) or relaunch_first(held, line)

    if not type_checked(session, line, log, harness, pending=stuck,
                        guard=lambda: notify.session_lock(name), veto=veto):
        log(f"WARN could not type the question into the {name} seat")
        return 1
    log(f"asked the {name} seat: {question}")
    typed()
    return ask_inbox(cfg, question, url, sha, log, asked=True)


# --- the tick ---------------------------------------------------------------
# The tick is a three-minute cron line, so it has to look after itself: one at a time, its own
# log kept small, and no single thing it cannot do -- a logged-out `gh` above all -- allowed to
# take the rest of it down with a traceback.


TICK_HUNG = 1800        # seconds a tick may hold the lock, or none end, before ak calls it hung
LOG_NAME = "watch.log"  # the tick's own log; cron only redirects into it
LOG_MAX = 5 * 1024 * 1024   # ... and it is rolled over to <name>.1 once it passes this
LOG_KEPT = f"{LOG_NAME}.1"  # one generation; there is nothing older to keep
LOG_OWNED = set()       # ... and the streams of ours found to be it, kept because a roll can
                        # unlink the file under them and an unlinked descriptor has no name


def state_path():
    return config.STATE / "watch.json"


def state_lock_path():
    return state_path().with_suffix(".lock")


def tick_lock_path():
    return config.STATE / "watch.tick.lock"


def log_path():
    return config.TMP / LOG_NAME


def tick_lock():
    """The held one-tick-at-a-time lock, or None because another tick already holds it.

    Cron starts a tick every three minutes whatever the last one is doing, and a tick that
    runs long is not rare: it reads every pane, waits on typed lines and talks to GitHub.  The
    state lock only serialises the writes around all of that, so two ticks could still be
    reading the same panes and typing into the same seats.  This one is taken first and held
    for the whole tick; the caller closes it, and a killed tick's kernel closes it for free.
    """
    handle = tick_lock_path().open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(f"{os.getpid()}\n")    # the write is also the stamp: mtime is when we began
    handle.flush()
    return handle


def tick_holder():
    """(pid, start stamp) from one observation of the file the holder wrote."""
    path = tick_lock_path()
    try:
        with path.open(encoding="utf-8") as handle:
            stamp = os.fstat(handle.fileno())
            try:
                pid = int(handle.read().strip() or 0)
            except ValueError:
                pid = 0
            if os.fstat(handle.fileno()).st_mtime_ns == stamp.st_mtime_ns:
                return pid, stamp.st_mtime
    except OSError:
        pass
    return 0, time.time()   # missing or changing: no evidence of a long-running holder


def tick_running():
    """(pid, seconds held) when a tick is in flight, else None: the question `--dry-run` asks.

    Asking is taking and letting go again, so this never creates the lock file: no lock file
    means no tick has ever run here, which is the same answer as a free one.
    """
    try:
        handle = tick_lock_path().open("r+")
    except OSError:
        return None
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            pid, began = tick_holder()
            return pid, max(0.0, time.time() - began)
        fcntl.flock(handle, fcntl.LOCK_UN)
    return None


TICK_FOLLOW_ENV = "AK_TICK_FOLLOW"  # set on a tick started by an ending tick: starts no chain
_TICK_TRIED = None                  # continuation marks that already spent a try in this tick


def _tick_env():
    """Ak's own environment for a tick started from a seat's look, free of seat variables."""
    env, home = versions.unpinned(owner.unmarked(config.owner_env())), os.path.normpath(str(Path.home()))
    dropped = {"TMUX", "TMUX_PANE", worker.RUN_MARKER, "AK_PARENT_RUN", "AK_RUN_LOG",
               "AK_RUN_ROLE", config.JOB_DIR_ENV, config.UNATTENDED_ENV, config.RULEBOOK_ENV,
               config.FIRST_PROMPT_ENV, config.PROVIDER_ENV, config.REMOTE_CONTROL_ENV,
               orch.MENU_ENV, TICK_FOLLOW_ENV}
    # Escape HOME/STATE literally so brackets or wildcards in them never act as globs.
    def matches(value, base, pat):
        return bool(re.match("^" + re.escape(base) + ".*".join(re.escape(p) for p in pat.split("*")) + "$", value))
    for name, data in config.manifests():
        launch, account = data.get("launch") or {}, data.get("account") or {}
        dropped.update(w.partition("=")[0] for f in ("env", "off")
                       for w in launch.get(f) or [] if isinstance(w, str) and "=" in w)
        state = (data.get("worker") or {}).get("state") or []
        pats = [*harness_load(name).seat_dirs(home),
                *((home, pat[1:]) if pat.startswith("~") else ("", pat)
                  for p in (account.get("drop"), *state)
                  if isinstance(p, str) and (p == account.get("drop") or f"${config.ACCOUNT_ENV}" in p)
                  for pat in (p.replace(f"${config.ACCOUNT_ENV}", "*"),))]
        names = [*(n for n in (account.get("env"),) if isinstance(n, str)),
                 *(m[1] for p in state if isinstance(p, str)
                   and (m := re.match(r"^\$([A-Za-z_][A-Za-z0-9_]*)", p)))]
        dropped.update(k for k in names if k in env
                       and any(matches(os.path.normpath(env[k]), base, pat) for base, pat in pats))
    for key in (*dropped, *(["DBUS_SESSION_BUS_ADDRESS"] if env.get("DBUS_SESSION_BUS_ADDRESS") == "disabled:" else [])):
        env.pop(key, None)
    saved = env.pop(aside_editor.OWNER, None)
    for key in ("VISUAL", "EDITOR"):
        if Path(env.get(key, "")).parts[-2:] == aside_editor.TOOL.parts:
            env.update({key: saved}) if saved else env.pop(key, None)
    return env


def start_tick(follow=False):
    """Start `ak watch` detached (`versions.installed_ak`, cron's program), in a session of its
    own outside the seat's terminal, scope and ak's frozen slice, appending to `log_path` in ak's
    environment.  The owner, 19 Nov 2026: "Obvisouly the account should switch if another has
    usage remaining. This should happen as fast as possible."; asked on 28 Nov 2026 whether to
    drop the switch at a dialog put away: "Restructure and build".
    With `follow`, mark it (`TICK_FOLLOW_ENV`) so its own end starts no further tick.
    """
    try:
        ak = versions.installed_ak()
        if not ak.is_file():
            return
        config.ensure_dirs()
        env, cwd, out_path = _tick_env(), Path.home(), log_path()
        if follow:
            env[TICK_FOLLOW_ENV] = "1"
        cmd = [sys.executable, str(ak), "watch"]
        # Move out of the seat's scope when inside the user manager (no --slice: pause.paused
        # freezes ak's slice, while cron runs outside it).  Outside it, no seat scope holds us.
        if orch.user_manager() and orch.can_scope():
            run, *literal = orch.seat_scope_run()
            cmd = [run, "--user", "--quiet", "--scope", *literal, "--", *cmd]
            env = orch.bus_env(env)
        with out_path.open("a") as out:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                             cwd=cwd, start_new_session=True, env=env)
    except (OSError, config.Error):
        pass


def tick_notice(*, since=None, line=None, ended=None, log=print):
    """One page per stop, then one unmentioned back line, retried only while each is due."""
    path = config.STATE / "watch.tick.page.json"
    try:
        # The stopped tick may hold watch.json's lock inside a pass. Its page must not wait
        # on it; this lock only serialises notices from overlapping cron processes.
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                stop = json.loads(path.read_text())
            except (OSError, ValueError):
                stop = {}
            if since is not None:
                # A holder may have finished while this observer was paused. The completion
                # clock survives deleting its notice, so a late look cannot reopen it.
                if since < generation(load_state().get("tick_completed_at")):
                    return
                if not stop or stop.get("back"):
                    stop = {"since": since}
                    # Keep the episode before sending: a sender killed after delivery still
                    # owes its back line, and the outbox already owns deduplication.
                    orch.replace_file(path, json.dumps(stop).encode())
                notify.page(f"tick-stopped:{stop['since']}", "ak ticks", line, line=line,
                            owed=True)
            elif stop:
                if notify.paged(f"tick-stopped:{stop['since']}"):
                    from .alive import lasted
                    back = stop.setdefault("back", ended)
                    orch.replace_file(path, json.dumps(stop).encode())
                    line = f"ak ticks end again after {lasted(back - stop['since'])}"
                    if notify.page(f"tick-back:{stop['since']}", "ak ticks", line, line=line,
                                   owed=True, mention=False):
                        return
                path.unlink(missing_ok=True)
    except PASS_ERRORS as exc:
        log(f"WARN tick notification did not run: {exc}")


def same_file(stream, found):
    """Is that stream's descriptor the file `found` was stat'ed from."""
    try:
        ours = os.fstat(stream.fileno())
    except (OSError, ValueError, AttributeError):
        return False
    return (ours.st_dev, ours.st_ino) == (found.st_dev, found.st_ino)


def log_files():
    """The two files that count as the tick's log: the live one and the generation behind it.

    A writer can be one roll behind and no more, because every line it writes rejoins the live
    log first.  So a descriptor on either of these is one the log owns -- whether this tick
    rolled it or an overlapping tick did, and whether or not this tick had written a line yet
    when that happened.
    """
    found = []
    for name in (LOG_NAME, LOG_KEPT):
        try:
            found.append(log_path().with_name(name).stat())
        except OSError:
            pass
    return found


def log_streams():
    """Which of our streams the log owns: cron's line is `>>watch.log 2>&1`, so both are it.

    Found by name the first time -- either name, so a tick that had not written a line when
    somebody else rolled is recognised too -- and remembered from then on, because the roll
    after that unlinks the file and a descriptor on an unlinked file answers to no name at
    all.  `ak watch` run by hand prints to a terminal and a test prints into a buffer, and a
    `2>` somewhere else is somebody else's file; none of those is ever claimed here.
    """
    files = log_files()
    for name in ("stdout", "stderr"):
        if any(same_file(getattr(sys, name), found) for found in files):
            LOG_OWNED.add(name)
    return [getattr(sys, name) for name in sorted(LOG_OWNED)]


def follow_log():
    """Put the streams the log owns back on whatever its name points at now.

    A roll is a rename, and cron opened the file rather than the name.  Our own roll leaves our
    descriptors on the generation just closed; an overlapping tick's roll leaves them there
    while we were not even looking -- and a writer left behind goes on filling a file the next
    roll unlinks, and never bounds anything again.  Reopening the name is how a writer rejoins
    the live log, whoever rolled it.
    """
    path = log_path()
    try:
        live = path.stat()
    except OSError:
        live = None
    behind = [stream for stream in log_streams()
              if live is None or not same_file(stream, live)]
    if not behind:
        return
    try:
        with path.open("a") as fresh:
            for stream in behind:
                stream.flush()      # what it wrote before the roll belongs in the roll
                os.dup2(fresh.fileno(), stream.fileno())
    except (OSError, ValueError):
        pass        # a log we cannot reopen is no reason to lose the tick


def log_lock_path():
    return config.STATE / f"{LOG_NAME}.lock"


def rotate_log():
    """Roll the log this tick is writing into over to one kept generation past LOG_MAX.

    Nothing else ever trims it: the cron line only redirects, with `>>`, and would append for
    years.  The roll is under a lock and the size is read again inside it, because two ticks
    that both saw the file oversized would otherwise both rename: the second rename would put
    the first one's brand-new log where the kept generation goes and unlink the generation
    itself -- five megabytes of history gone, and whoever still held it writing into nothing.
    Whether we rolled or somebody else did, we rejoin the live log before returning.  True
    when this call was the one that rolled.
    """
    if not log_streams():
        return False
    path, rolled = log_path(), False
    try:
        if path.stat().st_size > LOG_MAX:
            with log_lock_path().open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if path.stat().st_size > LOG_MAX:
                    path.replace(path.with_name(LOG_KEPT))
                    rolled = True
    except OSError:
        pass            # a log that cannot be rolled is no reason to skip the tick
    follow_log()
    return rolled


def tick_log(text):
    """Print one of the tick's lines, keeping the file it prints into bounded on the way in.

    The bound belongs on the write path and nowhere else: the cron line only redirects, so
    nothing will ever trim that file for us, and every tick has lines of its own to write --
    including the one that never gets the lock, which is the only thing still writing while
    another tick hangs on to it.  Flushed as it goes, so a log read while a tick is still
    running shows how far that tick has got.
    """
    rotate_log()
    print(text, flush=True)


class Stamped:
    """A stream of the tick's into its log: each line written to it, blank or not, whoever
    writes it -- a WARN printed to stderr, a traceback -- starts with its date and time, so two
    lines say how long what lay between them took.  Anything else it answers as the stream."""

    def __init__(self, stream):
        self.stream, self.last = stream, "\n"       # `last`: the character written last

    def write(self, text):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S ")
        for line in text.splitlines(keepends=True):
            # the character before decides too: `print` writes a line's `\r` and its `\n` apart
            starts = len((self.last + line[0]).splitlines()) > 1
            self.stream.write(stamp + line if starts else line)
            self.last = line[-1]
        return len(text)

    def __getattr__(self, name):
        return getattr(self.stream, name)


def note(text):
    """Write one line into the tick's log from outside a tick, dated as the tick's own are: what
    ak did by itself as a menu opened (`menu.tidy_log`)."""
    with log_path().open("a", encoding="utf-8") as stream:
        Stamped(stream).write(text + "\n")


def stamp_log():
    """Date every line this tick writes into its log from here on (`Stamped`).  A terminal's
    reader sees each line as it comes, so a stream that is not the log is left as it is."""
    log_streams()
    for name in LOG_OWNED:
        setattr(sys, name, Stamped(getattr(sys, name)))


def tick_ended():
    """What the `tick` line says of the last tick to end, and whether that silence is a hang."""
    try:
        tick = load_state()["tick"]
        slowest, took = tick["slowest"], tick["ended_at"] - tick["started_at"]
        age = time.time() - tick["ended_at"]
        said = (f"ended {terminal_mod.format_age(age)} ago, took {took:.1f} s, "
                f"slowest {slowest['pass']} {slowest['seconds']} s")
    except (KeyError, TypeError):   # a record no tick wrote says nothing ended
        return "no tick has ended yet", True
    if age < TICK_HUNG:
        return said, False
    return f"{said} · no tick has ended within {terminal_mod.format_age(TICK_HUNG)}", True


def tick_health():
    """The line `--dry-run` and `ak doctor` print: who holds the lock, when the last tick ended
    and what it took, how big the log is; and whether the tick reads as hung."""
    running = tick_running()
    lock = (f"lock held by pid {running[0]} for {int(running[1] // 60)} min" if running
            else "lock free")
    ended, hung = tick_ended()
    try:
        size = log_path().stat().st_size
    except OSError:
        size = 0
    kept = f"{LOG_NAME} {size / 1048576:.1f} MB of {LOG_MAX / 1048576:.0f} MB"
    return f"{lock} · {ended} · {kept}", hung


def generation(value):
    """An on-disk generation must be numeric, nonnegative and safely incrementable."""
    try:
        if (isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0
                and math.isfinite(math.nextafter(value, math.inf))):
            return value
    except OverflowError:
        pass
    return 0


def load_state():
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for key in ("reviewed", "own", "stalls", "seen_at", "after_merge"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    data["seen_at"] = {name: generation(stamp) for name, stamp in data["seen_at"].items()}
    data["stalls"] = {name: entry for name, entry in data["stalls"].items() if standing(name, entry)}
    return data


def tell_audit(cfg, log, now=None):
    """The tick's pass for the `audit` seat: the week's line (`audit.weekly`), else a stall's
    (`stuck.scan`), goes into the seat at its quiet prompt.  The seat is opened with the
    setting's models while there is neither a seat nor a record of one, resumed while its
    record is there and its process gone (`orch.ensure`), and left alone while the owner closed
    it on purpose: what the owner stopped stays stopped, and the line waits for them to open
    it.  Delivered at least once: the mark is kept in the line's record from tick to tick until
    the composer reads empty, and a tick that dies mid-line is finished by the next.  The one
    exception to "only a person opens a seat" (tests/test_key_audit_seat.py, 14 Oct, 17 Oct)."""
    from . import audit, stuck
    now = time.time() if now is None else now
    pending = stuck.read()
    # a stall's line in the composer is sent before a new week's is written to go after it
    found, write = (None if pending.get("typed") and not pending.get("delivered")
                    else audit.weekly(cfg, log, now)), audit.write
    if not found:
        found, write = stuck.scan(cfg, log, now), stuck.write
    if not found:
        return
    setting, state = found
    about = f"week {state['week']}" if state.get("week") else state["about"]
    name = config.resolve_session(audit.NAME)     # the name the owner may have given it since
    if seat_closed_by_owner(name):
        if not state.get("held"):
            state["held"] = True
            write(state)
            log(f"audit: the {name} seat was closed by the owner; its line about {about} "
                "waits for them to open it")
        return
    seat = orch.find(name)
    if not seat or seat.get("exited"):
        # the next tick types, once the harness sits at its prompt
        orch.ensure(cfg, name, log=log, saved=bool(seat) or name in orch.records(),
                    roles=setting, repo=config.REPO)
        return
    if any(seat.get(key) for key in ("resumable", "restart")):
        return

    def kept(mark):
        state["typed"] = mark
        write(state)

    if type_at_prompt(seat, state["line"], log, cfg=cfg, typed=state.get("typed"), receipt=kept):
        state["delivered"] = now
        write(state)
        log(f"audit: told the {name} seat about {about}")


@contextmanager
def state_lock():
    """Serialize lifecycle changes and watcher writes, including the read before each write."""
    config.ensure_dirs()
    with state_lock_path().open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def standing(name, stall):
    """That stall of a seat, or that `usage_refusal`; {} where it began before its owner typed past the alert of one
    (`stall_over`), though an older read holds it or puts it back: what is there then is a new one.  A login's and a
    safety check's ask on, and a limit acted on (`handled`) stays so."""
    stall = stall if isinstance(stall, dict) else {}
    if stall.get("kind") not in (None, "quiet") or stall.get("handled"):
        return stall
    began = _stamp(stall.get("since", stall.get("at")))
    return {} if began is not None and began < (_stamp(seat_read(name).get("stall_over")) or 0) else stall


def sync_seen(data, current):
    """A newer lifecycle generation wins over any stall record a tick kept in memory, and so does its owner typing
    past it since (`standing`)."""
    seen = data["seen_at"] = {name: generation(stamp)
                              for name, stamp in data.get("seen_at", {}).items()}
    changed = set()
    for name, stamp in current.get("seen_at", {}).items():
        stamp = generation(stamp)
        if stamp > seen.get(name, 0):
            changed.add(name)
            data["stalls"].pop(name, None)
            if name in current["stalls"]:
                data["stalls"][name] = dict(current["stalls"][name])
            seen[name] = stamp
    for name, entry in current["stalls"].items():
        if entry.get("told"):
            data["stalls"][name] = dict(entry)
    for name in [name for name, entry in data.get("stalls", {}).items() if not standing(name, entry)]:
        changed.add(name)
        del data["stalls"][name]
    return changed


def _write_state(data):
    tmp = state_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(state_path())


def save_state(data):
    with state_lock():
        _save_state_locked(data)


def _save_state_locked(data):
    current = load_state()
    sync_seen(data, current)
    # A menu may have completed boot recovery while this watcher was checking GitHub.
    for key in ("boot_id", "boot_resume"):
        if key in current:
            data[key] = current[key]
    _write_state(data)


def cut_off(cfg, name, moved=None):
    """(owed, line): what that seat owes once back, by what it was doing when its process went,
    and the line it is told -- both from one reading, since its harness, asked twice, can
    answer differently (`holding`).

    Its last look, unless its hook has spoken since, which is then the newest word.  Asking
    the owner, in a turn or not: its question kept or on screen, or its own unanswered `ak notify
    needs`.  Else in the middle of a turn: the ladder's own test -- a hook's prompt with no
    `Stop` after it, or a screen positively `working`, as it is once a question the turn asked
    was answered -- or one refused and left to its owner (`refusal_left`).
    A move to another account knows what it cut instead: `moved` says whether
    that was a turn, which goes on with ACCOUNT_LINE.  Where neither gives a line, an earlier
    relaunch's still owed (`marked_line`) is it.  Each owes `turn`.  Background work its
    process held goes after that line or alone, named, to be resumed or started again, and
    alone owes `work` unless it is only a watch (`WATCH`).  (None, None) for a seat that was
    idle or done and held nothing.  A turn a safety check refused owes `turn` as well, without a
    line where no hook told of it and `health` goes on with it.
    """
    cut = (_cut_line(cfg, name) if moved is None else ACCOUNT_LINE if moved else None
           ) or marked_line(name)
    work = holding(cfg, name, hook_facts(name))
    line = " ".join(filter(None, (cut, work and HELD_LINE.format(", ".join(work))))) or None
    with suppress(OSError):
        # only the record tells of a goal's (`refusal_left`): its hooks read as the turn before, over
        cut = cut or safety_refusal(orch.seat_plugin(config.session_record(name) or {}, cfg=cfg), name)
    # The owner decided on 27 Oct 2026 that a seat holding background work is reopened and told
    # what it held, as a mid-turn seat is: background work is never lost silently, and some
    # harnesses say nothing of it themselves.  A watch is not work.
    owed = "turn" if cut else "work" if any(kind != WATCH for kind in work) else None
    return owed, (line if owed or moved is not None else None)


def marked_line(name):
    """The line a relaunch marked for that seat (`relaunched`) for the tick to type, untyped and
    no prompt gone in since, else None. It can ask a reopened conversation just to read its
    handover between turns. A line its harness took as its first prompt (`launched`) went in,
    stamped or not."""
    # A harness that dies between its launch and reading that first prompt is not given the
    # line again: its rulebook still names the handover.  The owner, 12 Dec 2026, asked whether
    # to close that gap of seconds, which needs a mark a harness without prompt hooks never
    # clears: "Accept it".
    mark = seat_read(name).get("midturn")
    if (isinstance(mark, dict) and not mark.get("launched")
            and not prompted_since(name, _stamp(mark.get("at")) or 0)):
        return mark.get("line") or MIDTURN_LINE
    return None


def relaunch_first(name, line):
    """Whether that line waits for the one a relaunch marked for that seat (`marked_line`), read
    under its send lock: after any other, that one is dropped as told (`continue_turns`), and the
    turn it goes on with stays cut off."""
    return marked_line(name) not in (None, line)


def last_look(name, harness):
    """What that seat was last seen doing, for one with no screen left to read: its last look,
    unless its hook has spoken since. None where its harness is not one ak can read."""
    looked = seat_read(name)
    try:
        hooked, event, _text, when = hook_state(harness, seat_fact(name, harness))
    except config.Error:
        return None
    if when is not None and when != looked.get("hooked_at"):
        return {"state": hooked, "hooked": hooked, "hooked_at": when, "hooked_event": event}
    return looked


def _cut_line(cfg, name):
    harness = orch.seat_harness(config.session_records().get(name) or {}, cfg)
    looked = last_look(name, harness) if harness else None
    if looked is None:
        return None
    # asked on its card, whatever a look found since
    if (looked.get("state") == "asking" or seat_read(name).get("unasked")
            or owner_question(notify.last(name))):
        return ASKED_LINE
    if _turn_in_flight(harness, looked)[0] or refusal_left(cfg, name, harness):
        return MIDTURN_LINE
    return None


def asking_again(name, line):
    """On its record, the moment that seat goes back told to ask again (`notify.again`)."""
    if line and line.startswith(ASKED_LINE):
        seat_write(name, asked_again=time.time())


def resume_after_boot(cfg, dry_run=False, log=print):
    """Claim each owned, absent seat that still owes work before restarting it, once per
    kernel boot.

    The watch lock is shared with the menu. Claims survive a killed recovery pass; the boot
    is complete only after all candidates were considered. No run is launched or retried.
    A seat left to its owner stays closed until they open it (`left_closed`).
    A seat the owner closed stays closed, and so does one that owes nothing (`owes_work`) and
    was cut off owing nothing (`cut_off`) when the host went down: it reopens with its number,
    like any closed seat. A seat that died owing and came back on its own conversation is marked
    for `continue_turns`: otherwise it sits silent at its prompt, its turn, question or work lost.
    """
    if config.server_alias():
        # A client's seats, and the boot that cut them off, are its home's: asked first, before
        # the boot id is read, so the copy a standby takes over from keeps the home's claim.
        return
    from . import menu as menu_mod    # here, not at the top: the menu imports this module
    boot = boot_id()
    if not boot:
        return
    with nullcontext() if dry_run else state_lock():
        state = load_state()
        if state.get("boot_id") == boot:
            return
        if not state.get("boot_id"):
            # Installation is not evidence of a reboot. Establish the first tick's baseline.
            if not dry_run:
                state["boot_id"] = boot
                _write_state(state)
            return
        recovery = state.get("boot_resume", {})
        if not isinstance(recovery, dict):
            recovery = {}
        attempted = recovery.get("attempted", []) if recovery.get("id") == boot else []
        present = {seat["name"] for seat in orch.sessions()}
        try:
            records = menu_mod.run_records(cache=not dry_run)
        except (config.Error, OSError, ValueError):
            records = []
        index, now = transitions.supersession_index(records), time.time()
        for name, record in sorted(config.session_records().items()):
            if (name in present or name in attempted or not orch.resumable(record)
                    or seat_closed_by_owner(name) or left_closed(cfg, name)):
                continue
            owed, line = cut_off(cfg, name)   # read before the relaunch writes anything
            if not owed and not owes_work(name, own_runs(name, records), index, now):
                continue
            if dry_run:
                log(f"would resume {name} after reboot in {record.get('cwd')}")
                continue
            attempted = [*attempted, name]
            state["boot_resume"] = {"id": boot, "attempted": attempted}
            _write_state(state)       # a failed or interrupted launch is never repeated this boot
            try:
                orch.reopen(cfg, name, log=lambda _: None, detached=True, boot=boot, line=line)
                log(f"resumed {name} after reboot")
            except (config.Error, OSError) as exc:
                log(f"WARN could not resume {name} after reboot: {exc}")
        if not dry_run:
            state["boot_id"] = boot
            _write_state(state)


def slept(name):
    """Whether an older ak put that seat to sleep and it is not back yet: until `reopen_slept`
    brings it back it is an open seat away from its prompt, kept, and owed what any is."""
    name = config.resolve_session(name)     # a receipt names the seat as it was launched
    record = config.session_records().get(name) or {}
    return ((record.get("asleep") or 0) > (record.get("launched") or 0)
            and not seat_closed_by_owner(name))


def reopen_slept(cfg, log):
    """Each seat an older ak put to sleep (`slept`) back on its own conversation, as after a
    reboot, its mark dropped once it is back or the owner closed it: one that does not come back
    keeps it, and is tried again at the next tick."""
    for name in [name for name, record in config.session_records().items() if "asleep" in record]:
        if slept(name):
            try:
                orch.resume(cfg, name, log=lambda _: None, detached=True, hand_over=False)
            except (config.Error, OSError) as exc:
                log(f"WARN could not reopen {name}, which an older ak had put to sleep: {exc}")
                continue
            log(f"reopened {name}, which an older ak had put to sleep")
        config.update_session(name, asleep=None)


def relaunched(name, harness, line, at, boot=None, account=False, launched=None, tick=False):
    """Mark the line a seat relaunched at `at` goes on with, for `continue_turns`; `account`
    marks a move to another account, whose line the same tick types.

    Where its harness took the line as its first prompt (`orch.takes_line`, or `launched`
    when given) the mark only waits for that prompt; elsewhere the tick types it once the
    screen has read at its prompt with an empty composer for half a second (`INBOX_WARMUP`
    at most from when this mark was written, `back`).  With `tick`, ask for the seat and start
    a tick where the tick must type it.
    """
    took = orch.takes_line(harness) if launched is None else bool(launched)
    name = config.resolve_session(name)
    # Sample `back` under `seat_lock` so time spent waiting on the lock does not eat the wait.
    try:
        with seat_lock(name):
            _seat_put(name, seat_read(name), {"midturn": {
                "boot": boot or boot_id(), "at": at, "back": time.time(),
                "line": line, **({"launched": True} if took else {}),
                **({"account": True} if account else {})}})
    except (OSError, config.Error) as exc:
        if not terminal_mod.taken():
            print(f"WARN could not record what {name} is doing: {exc}", file=sys.stderr)
    if tick and not took:
        # Without starting a tick, a seat reopened or restarted on a harness that takes no
        # first prompt waits up to three minutes for cron's tick.  Measured 7 Dec 2026 on
        # installed ak 1e74ed047 with two real harnesses (0.174.0 and 2.4.5) in a sealed box,
        # a turn's request held open: killed mid-turn, relaunched by pane-died 0.3 to 1.5 s
        # later, nothing typed in 15 s (4 of 4 runs) until a tick typed it 0.1 to 1.1 s after
        # start; owner Restart on another model mid-turn, relaunched 0.03 to 0.07 s later,
        # nothing typed in 15 s (4 of 4 runs) until a tick typed it 0.1 to 0.2 s after start.
        # The owner, 19 Nov 2026: "This should happen as fast as possible."; of every harness,
        # 26 Nov 2026: "All should work the same way with ak."  Ask for the seat and start a
        # tick so the tick stays the only process that types a marked line.
        seat_pass.ask(name)
        start_tick()


def _wait_prompt(session, harness, wait):
    """Wait for `session` to read at its prompt with an empty composer for half a second
    (SENT_POLL), polling at SENT_POLL, till `wait` seconds have passed after polls that read
    something drawn or BLANK_WAIT after polls that read its pane blank."""
    # Go on once the prompt holds empty for half a second rather than sleeping the full
    # INBOX_WARMUP while the harness sits waiting.  Measured on installed ak (2ddb06785),
    # 1 Dec 2026, on the two harnesses whose move types the line: the first read at its prompt
    # with an empty composer at 1.5 s, was typed at 9.9 s and asked the second login at 10.9 s
    # (the other at 9.8 s); waiting half a second at an empty prompt typed it at 2.4 s and
    # asked the second login at 5.7 s (the other at 3.6 s), every line landing once.  The
    # owner, 19 Nov 2026: "Obvisouly the account should switch if another has usage remaining.
    # This should happen as fast as possible."; 26 Nov 2026: "All should work the same way
    # with ak."
    left, blank_left, blank, ready_for, last = wait, BLANK_WAIT, False, None, time.monotonic()

    def advance(slept=0.0, after_blank=False):
        nonlocal left, blank_left, ready_for, last
        now = time.monotonic()
        # Count faked sleeps too so a test stubbing `time.sleep` is not held for real time.
        dt = max(slept, now - last)
        if after_blank:
            blank_left -= dt
        else:
            left -= dt
        last = now
        if ready_for is not None:
            ready_for += dt

    # Either budget used up ends the wait, so a capture running over one is never paid for out
    # of the other and the whole wait stays within both and its last capture and sleep.
    while min(left, blank_left) > 0:
        pane = None
        try:
            if harness:
                pane = (pane_capture(session, timeout=left) if pane_text is _PANE_TEXT
                        else pane_text(session))
            ready = bool(pane and screen_state(harness, pane)[0] == "at_prompt"
                         and composer_draft(harness, pane) == "")
        except (config.Error, OSError):
            ready = False
        advance(after_blank=blank and pane is not None)     # a capture not given is `wait`'s
        blank = pane is not None and not pane.strip()
        if ready:
            if ready_for is None:
                ready_for = 0.0
            elif ready_for >= SENT_POLL:
                return
        else:
            ready_for = None
        if min(left, blank_left) <= 0:
            return
        step = min(SENT_POLL, blank_left if blank else left)
        time.sleep(step)
        advance(step, after_blank=blank)


def prompted_at(name):
    """When the last prompt went into that seat, or 0 with none (`plan.prompted`)."""
    from . import plan as plan_mod
    return plan_mod.prompted(name)[0]


def prompted_since(name, at):
    """Has a prompt gone into that seat since `at` (`prompted_at`)?"""
    return prompted_at(name) > at


def _unprompted(name, text):
    """When ak last typed that line into that seat (`_send_line`'s receipt), where the seat has
    stamped prompts, though none since, nor has ak given it an Enter since (`_send_enter`):
    nothing has sent it.  Else None: keys are read in their order, so either took the line along.
    ak's own Enter counts as the seat's harness now may stamp none, the stamp an earlier one's."""
    at = max((sent["at"] for sent in notify.typed_since(name, 0) if sent.get("text") == text),
             default=0)
    prompted = prompted_at(name)
    return at if prompted and max(prompted, seat_read(name).get("entered_at") or 0) <= at else None


def continue_turns(cfg, log, accounts=False, names=None):
    """Continue rebooted seats or have them ask again, or (`accounts`) continue seats reopened
    on another subscription; of `names` only, where given. Return seats observed taking a prompt
    and publish their new screens on account moves.

    The mark goes on once the relaunch is back and comes off once the line has landed, so a
    send that failed -- or a tick killed in the warmup -- is tried again by the next tick,
    MIDTURN_TRIES times in all; unread-input deferrals spend none of those tries.
    Only the tick types it, and ticks never overlap, so no two
    passes send the same line.  A mark from another boot, a seat gone again, and a seat that
    has been prompted since it came back -- by the line, or by him, finished or not -- need
    no line at all, and that is read under the send's own lock, just before each keystroke.
    A question the seat put to the owner holds no line back: that turn went on after asking.
    The re-ask is a new prompt and waits, sparing its tries, for a quiet one, read under that
    lock too: nothing running, asked or typed there.
    A rename carries the mark. `prompted_since` reads prompts under every name the seat had.
    A line the relaunch gave its harness as its first prompt is never typed: a harness without
    prompt hooks stamps none, and typing it again would start a second turn.  Its mark holds
    till the prompt is stamped, or for MIDTURN_TRIES passes.
    """
    boot = boot_id()
    prompted = {}
    for name in config.session_records() if names is None else names:
        mark = seat_read(name).get("midturn")
        if not isinstance(mark, dict) or bool(mark.get("account")) != accounts:
            continue
        if not mark.get("launched") and config.paused(name):
            continue
        mark_key = lambda entry: (name, json.dumps(entry, sort_keys=True, default=repr))
        if _TICK_TRIED is not None and mark_key(mark) in _TICK_TRIED:
            continue
        at = mark.get("at") if isinstance(mark.get("at"), (int, float)) else 0
        line = mark.get("line") or MIDTURN_LINE
        session = orch.find(name) if mark.get("boot") == boot else None
        session = session and _harness_session(session)
        if mark.get("launched"):
            waited = (mark.get("tries") or 0) + 1
            if session and not session.get("exited"):
                if prompted_since(name, at):
                    prompted[name] = session
                elif waited < MIDTURN_TRIES:
                    replace_midturn(name, mark, updated := {**mark, "tries": waited})
                    _TICK_TRIED is not None and _TICK_TRIED.add(mark_key(updated))
                    continue
        elif session and not session.get("exited"):
            # Count the wait from `back` (when the relaunch was back and marked), not `at` before
            # it: a slow relaunch otherwise leaves nothing of INBOX_WARMUP for the prompt to draw.
            # Measured 8 Dec 2026 on installed ak 0040a9dfb with a real 2.4.6 harness in a sealed
            # box, a seat on an added subscription restarted on another model mid-turn (4 runs):
            # the login check ran 5.7 to 8.0 s before the relaunch (6.5 to 9.5 s after Restart),
            # the tick began within 0.3 s and its wait ended at 10.0 to 10.2 s before the prompt
            # drew at 10.9, 13.9 and 13.4 s in three runs; counted from `back`, the tick typed in
            # 4 of 4 runs, 0.3 to 0.6 s after the prompt drew, with 4.7 to 6.1 s left.  The owner,
            # 19 Nov 2026: "This should happen as fast as possible."; 26 Nov 2026: "All should work
            # the same way with ak."
            back = _stamp(mark.get("back"))
            wait = (max(at, back) if back is not None else at) + INBOX_WARMUP - time.time()
            if wait > 0:
                _wait_prompt(session, seat_model(cfg, session["name"])[0], min(wait, INBOX_WARMUP))
            # Past that wait a pass does not wait for a seat still loading: the line is typed
            # only where the send's own read finds the composer empty (`type_checked`), and
            # deferred there it keeps its mark for a later pass.  Measured 10 Dec 2026 with a
            # real 2.4.6 harness in a sealed box (2 runs): the line went in 12.4 and 12.3 s after
            # the prompt drew.  A wait there failed thirteen review rounds on 10 and 11 Dec: it
            # sees what follows the loading screen, a turn the harness began itself or a draft
            # whose words read like one.  The owner, 11 Dec 2026, asked whether to drop that wait
            # or build a watcher outside the tick: "Drop it".
            harness, found = look_at(session, cfg=cfg)
            if accounts and found.get("state") in ("draft", "asking") or found.get("screen_busy"):
                continue
            flight, began = _turn_in_flight(harness, found) if harness else (False, None)
            if not (flight and isinstance(began, (int, float)) and began > at):
                tries = (mark.get("tries") or 0) + 1
                quiet, replaced = [], False     # screen read once before typing; mark each lock

                def stale(held):
                    nonlocal replaced
                    if held != name or seat_read(held).get("midturn") != mark:
                        replaced = True
                        return True
                    if line.startswith(ASKED_LINE) and not quiet:
                        quiet.append(quiet_prompt(session, held, cfg))
                    return quiet == [False] or prompted_since(held, at)
                sent = type_into(session, line, log, stale, asked=True)
                if sent:
                    prompted[name] = session
                    log(f"told {name}: {line}")
                elif prompted_since(name, at):
                    log(f"{name} was prompted since it came back: no line")
                elif replaced or sent is None or quiet == [False]:
                    continue
                elif tries < MIDTURN_TRIES:
                    replace_midturn(name, mark, updated := {**mark, "tries": tries})
                    _TICK_TRIED is not None and _TICK_TRIED.add(mark_key(updated))
                    log(f"WARN {name}: its line did not land; the next tick tries again")
                    continue
                else:
                    log(f"WARN {name}: its line did not land in {tries} tries")
        replace_midturn(config.resolve_session(name), mark)
    if accounts and prompted:
        records = _health_records()
        for session in prompted.values():
            announce_state(session, cfg=cfg, records=records, look=True)
    return set(prompted)


def _own_lines(name, harness, session, *, mark=None, pane=None, owner=True):
    """Lines ak owns in that seat's composer (mark, fixed, resume key, or `own_line`);
    one home read by `finish_own_lines`, `seat_account` and `continue_with`."""
    resume = config.manifest(harness).get("resume")
    key = resume.get("key") if isinstance(resume, dict) else None
    marked = (mark.get("line") or MIDTURN_LINE) if isinstance(mark, dict) else None
    return (marked, ACCOUNT_LINE, OLD_ACCOUNT_LINE, MIDTURN_LINE, MOVED_LINE, ASKED_LINE, CONTINUE_LINE,
            key, own_line(name, harness, session, pane=pane, owner=owner))


def _held_own_line(name, harness, session, cfg, *, mark=None, pane=None, owner=True):
    """Which line of ak's own (`_own_lines`) that seat's composer holds alone, else None."""
    pane = pane_text(session) if pane is None else pane
    return next((line for line in _own_lines(name, harness, session, mark=mark, pane=pane, owner=owner)
                 if line and composer_holds(name, session, line, cfg, exact=True, harness=harness, pane=pane, owner=owner) == "line"), None)


def finish_own_lines(cfg, log):
    """Finish a fixed ak line, or one ak typed into the seat's conversation (`own_line`), left in
    its composer, even after its retries were spent.

    The screen decides, without a mark: only that line alone gets its locked Enter.  A seat's
    `continue_turns` mark is the one exception: its line, a handover's too, was typed past an
    open question, so its Enter is too, and once it lands, alone or drawn late beside the line
    seen here, the mark comes off, as that pass's own send takes it; its composer holding that
    line defers `continue_turns` until then.
    A login that ended (`login_ended`) holds no Enter back, a title's neither: its owner types
    /login into that composer, and a move to another login waits for it to be empty.
    Delivery remains at least once, as it does for every line ak types.
    """
    for session in orch.sessions():
        if session.get("legacy") or any(session.get(key) for key in orch.CLOSED):
            continue
        name, session = session["name"], _harness_session(session)
        harness, _ = seat_model(cfg, name)
        if not harness:
            continue
        mark = seat_read(name).get("midturn")
        marked = (mark.get("line") or MIDTURN_LINE) if isinstance(mark, dict) else None
        line = _held_own_line(name, harness, session, cfg, mark=mark)
        sent = []       # the lines each Enter went on: the last is the one confirmed
        if line and type_checked(
                session, line, log, harness, pending=True, entered=sent.append,
                guard=lambda: notify.session_lock(name),
                veto=lambda held: line != marked
                and (holds_typing(held)
                     # read again under the lock: the seat may have changed conversation
                     or line not in _own_lines(held, harness, session, mark=mark))
        ) and marked and terminal_mod.keyed(marked) in sent[-1]:
            replace_midturn(name, mark)


# --- the session babysitter -------------------------------------------------
# A seat stopped on its harness's own error is not a seat that needs the user: it needs a
# keystroke.  Every tick reads the tail of every toolkit seat's pane, and where the harness's
# own words for `I have given up` are in it, types the one thing that starts it again -- never
# before the line has stood for three minutes, never twice within three minutes, and never into
# a pane that is not showing one. Auth expiry asks for login immediately without typing.
# An unchanged terminal failure with no known signature asks for inspection after an hour.
# Ordinary output and idle prompts are not evidence of a blocked session.
# A quota waits for its provider, a usage-limit reset held or not -- only the owner spends
# one -- and known windows are waited out even past an hour. Otherwise an hour of the same is
# the end of it: the user is asked once, by menu number, and nothing is typed into that seat
# again until they open it and it makes progress.

# Everything a harness shows on its screen is its adapter's, in adapters/<harness>.toml beside
# adapters/<harness>.sh: the words it uses for a stall, a quota and an expired login, what its
# composer and footer look like, and the rules that say whether it is working, asking or back
# at its prompt.  Nothing here names a harness, so a new one plugs in with those two files.
RULE = r"[─━═\-╭╮╰╯┌┐└┘]+"
# The marks a composer's prompt row opens on, in any harness, for every reader: one a reader
# misses hides the composer, and a harness may draw another for one effort of a model (`»`).
PROMPT = "❯›⟩»"
FOOTER = re.compile(rf"(?:{RULE}|[>{PROMPT}])$", re.I)
_SCREEN = {}


def _pattern(source, path, flags=0):
    try:
        return re.compile(source, flags) if source else None
    except re.error as exc:
        raise config.Error(f"{path}: {exc}")


def _read_home_config(path):
    return config._read_toml(path) or {}


def _home_config():
    """Home config.toml as a dict, {} when missing or unreadable; read once per look pass."""
    path = config.HOME / config.CONFIG_NAME

    def read():
        try:
            return parsed.read(path, _read_home_config)
        except (OSError, config.Error):
            return {}
    return look.once(("home_config", os.fspath(path)), read)


def _answer_on(name, path, cfg=None):
    """Whether the config switch reader a rule's `answer_if` names is on (off on a bad value)."""
    if not isinstance(name, str) or name not in config.SWITCHES:
        raise config.Error(f"{path}: unknown answer_if {name!r}")
    try:
        return bool(getattr(config, name)(_home_config() if cfg is None else cfg))
    except config.Error:
        return False


def _rule(entry, path, cfg=None):
    """One [[rule]] table, with its marks folded and its patterns compiled."""
    if not isinstance(entry, dict) or entry.get("state") not in LIVE:
        raise config.Error(f"{path}: every [[rule]] needs state = one of {', '.join(LIVE)}")

    def marks(key):
        return tuple(str(m).lower() for m in entry.get(key) or ())
    if entry.get("whole") and not entry.get("rows"):
        raise config.Error(f"{path}: a [[rule]] with whole = true needs rows")
    answer = str(entry.get("answer") or "")
    if (gate := entry.get("answer_if")) is not None and not _answer_on(gate, path, cfg):
        answer = ""
    return {"id": str(entry.get("id") or entry["state"]), "state": entry["state"],
            "lines": max(1, int(entry.get("lines", 8))), "all": marks("all"),
            "any": marks("any"), "none": marks("none"), "row": _pattern(entry.get("row"), path),
            # one pattern over the window's rows as drawn, read together: a frame no row alone is
            "rows": _pattern(entry.get("rows"), path, re.M),
            # that pattern reads every content row of the capture, not the `lines` of its tail:
            # what a harness draws without a cap, a queue or a composer, can push the row it
            # starts on above any tail; `raw_rows` then reads only the raw rows it matched, and
            # nothing else of the rule reads past the tail
            "whole": bool(entry.get("whole")),
            "raw_rows": _pattern(entry.get("raw_rows"), path, re.M),
            "newest": _pattern(entry.get("newest"), path), "chrome": bool(entry.get("at_composer")),
            "picker": bool(entry.get("picker")),
            # the key that puts away what it reads, sent before a look (`dismiss`); cleared while
            # `answer_if`'s config reader is off so every reader of `answer` sees one truth
            "answer": answer}


def screen(harness):
    """The compiled `[screen]` chrome and `[[rule]]` list of that harness's adapter manifest."""
    data = config.manifest(harness)
    path = f"adapters/{harness}.toml"
    rules = data.get("rule") or ()
    gates = [entry["answer_if"] for entry in rules
             if isinstance(entry, dict) and entry.get("answer_if") is not None]
    cfg = _home_config() if gates else None
    key = tuple((gate, _answer_on(gate, path, cfg)) for gate in gates)
    cached = _SCREEN.get(harness)
    if cached is not None and cached[0] is data and cached[1] == key:
        return cached[2]
    block = data.get("screen") if isinstance(data.get("screen"), dict) else {}
    under = tuple(block.get("under_footer") or ())
    footer = "|".join(f"(?:{part})" for part in (*(block.get("footer") or ()), *under))
    built = {"composer": _pattern(block.get("composer"), path),
             "card_hidden": _pattern(block.get("card_hidden"), path, re.M),
             "footer": _pattern(f"(?:{footer})$" if footer else None, path, re.I),
             "ruled": bool(block.get("ruled")),
             "boxed": bool(block.get("boxed")),
             "folds_over": block.get("folds_over") if isinstance(block.get("folds_over"), int)
             else None,
             "queue_rows": (v if isinstance(v := block.get("queue_rows"), int)
                            and not isinstance(v, bool) else None),
             # the keys that skip a question waiting there, to it, skip, back, and what tmux has to find as it
             # sends them (`put_away`)
             "queue_skip": tuple(block.get("queue_skip") or ()), "queue_shut": block.get("queue_shut"),
             "queue_open": block.get("queue_open"),
             "folded": _pattern(block.get("folded"), path),
             "scrolled": _pattern(block.get("scrolled"), path),
             # the top rule of a ruled composer scrolled past its height, opening it in place of
             # its prompt row (`ruled_composer`)
             "scrolled_top": _pattern(block.get("scrolled_top"), path),
             # it scrolls a draft taller than its composer's box inside it: the box is whole
             # on the screen, however tall the draft (`screen_state`)
             "scrolls": block.get("scrolls") is True,
             "away": _pattern(block.get("away"), path),
             "draft": _pattern(block.get("draft"), path, re.M),
             "faint": tuple(colour for colour in block.get("faint") or ()
                            if isinstance(colour, str)),
             # the rows under its footer that no rule reads: its tray's, and its footer's own
             "tray": _pattern("|".join((*filter(None, [block.get("tray")]), *under)), path),
             # the background work it draws running, where it draws it (`screen_holds`)
             "held": _pattern(block.get("held"), path, re.M),
             # the top row of a pane that draws a side chat (`side_chat`)
             "side": _pattern(block.get("side"), path),
             # it keeps the terminal cursor in its composer's box while keys go there
             # (`off_composer`)
             "cursor": block.get("cursor") is True,
             # the keys that hand its composer to $VISUAL, ak's editor (`seat_editor`)
             "editor": tuple(key for key in block.get("editor") or ()
                             if isinstance(key, str) and key),
             # what the screen shows, read whole, before each of the last of them goes in, each
             # typed into a menu the key before it opens in its own time (`_edit`)
             "editor_shows": tuple(_pattern(shown, path, re.M) for shown
                                   in block.get("editor_shows") or ()
                                   if isinstance(shown, str) and shown),
             # a paste that editor would lose or never takes (`_may_paste`)
             "pasted": _pattern(block.get("pasted"), path),
             "rules": [_rule(entry, path, cfg) for entry in rules]}
    _SCREEN[harness] = (data, key, built)
    return built


def _words(harness, table, key):
    """A list of the harness's own words from its manifest, or () where it declares none."""
    block = config.manifest(harness).get(table)
    values = block.get(key) if isinstance(block, dict) else None
    return tuple(word for word in values if isinstance(word, str)) if isinstance(values, list) else ()


def stalls(harness):
    """That harness's own terminal words for `I have given up`."""
    return _words(harness, "stall", "signatures")


def quotas(harness):
    """The subset of them that is a spent provider window rather than a fault."""
    return _words(harness, "stall", "quotas")


def refusals(harness):
    """The provider declined the turn; older manifests may name only spent windows."""
    return _words(harness, "stall", "refusals") + quotas(harness)


def terminal(harness):
    """The kind of its event log's terminal record: the run's own last word, failure or not."""
    block = config.manifest(harness).get("stall")
    value = block.get("terminal") if isinstance(block, dict) else None
    return value if isinstance(value, str) and value else None


def restores_prompt(harness):
    """Whether that harness puts a refused prompt back into its input field (`[stall]`)."""
    block = config.manifest(harness).get("stall")
    return isinstance(block, dict) and block.get("restores_prompt") is True


def auth_expiry(harness):
    """(title, remedy, signatures): its words for an expired login, and how to fix it.

    These are auth errors, never capacity errors: even an old stop latch must not hide them.
    Sources and installed versions are recorded in tests/fixtures/README.md.
    """
    block = config.manifest(harness).get("auth")
    if not isinstance(block, dict):
        return (None, None, ())
    return (block.get("title"), block.get("remedy"), _words(harness, "auth", "signatures"))


def _stamp(value):
    """A moment, or None where nothing is one: a bool is an int, and `True` is not a time."""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def stop_marks(harness, pane, found, previous, at):
    """What this look adds to the two marks the end-of-turn rule reads, or nothing at all.

    `turn_began` is when the turn behind what is on the screen began, as near as anything
    watching can say it.  A seat caught working says it exactly.  A seat at its prompt saying
    something it was not saying at the last look says a turn ended between the two, and that
    turn began no earlier than that look -- a bound, never later than the truth, so a question
    recorded during the turn always falls inside it.  Mid-turn output moves nothing: only a
    seat at its prompt has ended anything.  The tighter of the two bounds is the one kept.

    Every screen that draws a row comes through live_state, so a turn no tick was awake for
    is still marked by the menu draw that saw it, and a turn shorter than the gap between two
    looks is still marked by the words it left behind.

    A seat that has said the same thing since it was first seen, and was never once caught
    working, has ended no turn anything here watched: it has no `turn_began`, and stop_nudge
    leaves it alone unless its plan owes a line.
    """
    if found.get("screen_busy"):
        return {}       # an ambiguous busy pane cannot move main-turn output marks
    if found["state"] == "working":
        return {} if previous.get("state") == "working" else {"turn_began": found["began"]}
    if found["state"] != "at_prompt" or side_chat(harness, pane):
        return {}       # a dialog, a half-typed line or another chat's words end no turn and begin none
    said = progress_output(harness, pane_tail(pane))
    spoke = previous.get("stop_said") != said       # it has said something it was not saying
    came = previous.get("state") != "at_prompt"     # ... or it has only just got back here
    if not spoke and not came:
        return {}
    # Words go on standing only while the seat stays at its prompt showing them.  Away and
    # back, they start again: a turn that ended on the very same words it began with is
    # still a turn, and the completion look judges that new episode.
    marks = {"stop_said": said, "stop_said_at": at}
    # A turn ended between the last look and this one if the words changed, or if the seat
    # was caught working and is stopped now.  A composer typed into and cleared again is
    # neither, and moves nothing.
    if spoke or previous.get("state") == "working":
        seen, began = _stamp(previous.get("stop_said_at")), _stamp(previous.get("turn_began"))
        if seen is not None and (began is None or seen > began):
            marks["turn_began"] = seen
    return marks


def stop_enforced(harness):
    """Does the whole end-of-turn rule have to be typed at this harness, for want of a hook?

    A harness with no blocking end-of-turn hook says `[stop] enforce = "nudge"`
    and its completion look applies the same test to its screen.  On any other, its hook judges
    the stops it sees and the tick only sends back a seat owing a line (`stop_nudge`).
    """
    block = config.manifest(harness).get("stop")
    return bool(isinstance(block, dict) and block.get("enforce") == "nudge")


LOGIN_IN_AK = "log in again from ak"


def login_reason(harness):
    """The one sentence a seat blocked on an expired login says, on every screen.

    The remedy is that harness's own, out of `[auth] remedy` in its manifest, so nothing
    here names a harness or knows what logging into one looks like.  A manifest that names
    no remedy has no login inside its seat: one sign-in from ak serves every seat of it.
    """
    remedy = auth_expiry(harness)[1]
    step = f"open it and {remedy}" if isinstance(remedy, str) and remedy else LOGIN_IN_AK
    return f"{harness} login expired: {step}"


def login_notice(name, harness):
    """The card a seat blocked on an expired login sends, under the same rule as `login_reason`."""
    title, remedy, _ = auth_expiry(harness)
    step = (f"open the host, press this session's number, and {remedy}"
            if isinstance(remedy, str) and remedy else LOGIN_IN_AK)
    return f"{name} ({title or harness}) needs login: {step}."


def logged_out(harness, auth_out):
    """The tick's record of that harness being unable to authenticate, or None.

    `auth_out` is to a login what `gh_out` is to `gh`: the tick asks the `auth` verb and
    writes down what it found, and every screen reads the record instead of forking a
    subprocess per draw.  Only a recorded `no` blocks a seat -- a harness nobody has asked
    about yet, and one whose adapter declares no `auth` verb, block nothing.
    """
    found = (auth_out or {}).get(harness)
    return found if isinstance(found, dict) and found.get("ok") is False else None


def logged_in(harness, auth_out):
    """Whether the record says that harness positively authenticated.

    Not the opposite of `logged_out`: a verb that could not answer is neither, and an
    episode ends on a `yes` and on nothing else.  An adapter that is briefly unrunnable is
    not somebody logging back in, and treating it as one would retract a card the owner
    still has to act on and restart work nothing has authenticated.
    """
    found = (auth_out or {}).get(harness)
    return bool(isinstance(found, dict) and found.get("ok") is True)


def several_logins(cfg, provider):
    """Whether that provider lists several logins: one that ended holds its own seats alone, until another
    takes them (`seat_account`), and the harness's one answer (`record_auth`) none of them."""
    return bool(config.accounts(cfg, provider))


def record_auth(state, harness, *, fresh=False, now=None, answers=None):
    """Ask that harness's `auth` verb, once per pass, and keep the answer in `auth_out`.

    The seat's login, not a worker's: `auth seat` is the interactive one, and where a harness
    has a worker credential of its own the two expire apart -- answering a seat with the
    token its workers use would hide a screen saying `Please run /login`.  A run parked on
    the worker login needs no record: being parked is its own evidence.

    `since` is when this episode of being logged out began: it stands until the verb passes
    again, so the seat's word and its card keep one beginning however many passes it lasts
    and whatever the pane shows in between.  `fresh` asks again inside the same pass, which
    is what a pane showing that harness's own logout words is for.

    A verb that did not answer writes nothing at all: the last real answer stands, so an
    adapter that is briefly unrunnable neither raises a login nor lifts one.
    """
    # One answer a harness, whatever provider a seat of it runs on: where a harness runs the
    # models of two providers and one's login is out, the other's seats are held and read an
    # expired login too (review of #4579, 2 Dec 2026).  Holding only the seats of the provider
    # that is out failed eight reviews in two designs on 7 Dec 2026: an answer kept for each
    # provider left a stall, a page or a parked run's hold with the wrong provider after a
    # model change, and an exemption kept beside the harness's answer gave the tick, `ak orch
    # why` and the pages different answers.  The owner, 8 Dec 2026, asked whether to drop the
    # case or keep trying: "Drop it".
    now = time.time() if now is None else now
    if answers is None or harness not in answers or fresh:
        ok, why = worker.auth_ok(harness, seat=True)
        if answers is not None:
            answers[harness] = (ok, why)
    else:
        ok, why = answers[harness]
    record = state.setdefault("auth_out", {})
    previous = record.get(harness)
    if ok is None:
        return previous if isinstance(previous, dict) else {"ok": None, "why": why, "at": now}
    since = previous.get("at") if isinstance(previous, dict) and previous.get("ok") is ok else now
    record[harness] = {"ok": ok, "why": why, "at": since}
    return record[harness]


TOKEN_LIFE_DAYS = 365    # a worker token lives exactly one year from its file's date
TOKEN_WARN_DAYS = 14     # ... and from this many days out the ak screen says it
TOKEN_POLL_EVERY = 86400  # the verb is asked at most once a day; a new file date asks at once


def token_ends(mtime):
    """When the worker token in a file dated `mtime` dies, as the `auth` verb dates it."""
    return mtime + TOKEN_LIFE_DAYS * 86400


def token_files(shown=False):
    """{harness: its `[worker_token]` table} for every harness declaring a token of its own,
    off `config.manifests(shown)`.  A harness that declares no table has no worker token, and
    nothing here names one or asks about one.
    """
    found = {}
    for harness, data in config.manifests(shown):
        block = data.get("worker_token")
        file = block.get("file") if isinstance(block, dict) else None
        remedy = block.get("remedy") if isinstance(block, dict) else None
        if (isinstance(file, str) and file and file not in (".", "..")
                and Path(file).name == file and isinstance(remedy, str) and remedy):
            found.setdefault(harness, block)
    return found


def token_warning(record):
    """The reason every session reads while that worker token dies, or None.

    The tick keeps the record; this only reads it.  A file nobody wrote is no token and
    warns of nothing -- without it the workers use the seat's own login, which has its
    own expiry and its own rung.
    """
    if not isinstance(record, dict):
        return None
    harness, remedy = record.get("harness"), record.get("remedy")
    if not harness or not remedy:
        return None
    if record.get("expired"):
        return f"{harness} worker token expired: {remedy}"
    days = record.get("days")
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= TOKEN_WARN_DAYS:
        return None
    return f"{harness} worker token expires in {days} days: {remedy}"


def token_alert(token_out):
    """(reason, since) of the first warning worker token, sorted by harness, or (None, None)."""
    if not isinstance(token_out, dict):
        return None, None
    for harness in sorted(token_out):
        reason = token_warning(token_out[harness])
        if reason:
            return reason, token_out[harness].get("at")
    return None, None


def token_dead(token_out):
    """The records of `token_out` whose worker token has expired: what pages the owner (rung 1c).
    One that only nears its day stands on the ak screen instead (`token_standing`)."""
    if not isinstance(token_out, dict):
        return {}
    return {harness: record for harness, record in token_out.items()
            if isinstance(record, dict) and record.get("expired")}


def token_standing(now=None):
    """The worker token's note (`worker_token_note`) while the ak and `c` screens show it --
    from TOKEN_WARN_DAYS out, and once it has expired -- else None."""
    note = worker_token_note(now)
    days = re.search(r"\(in (\d+) days\)", note or "")
    return note if note and ("expired" in note or days and int(days.group(1))
                             <= TOKEN_WARN_DAYS) else None


def remind_worker_tokens(token_out, now=None):
    """Page the owner once a local day while a worker token ends within a login's window
    (`logins.REMIND_WITHIN`), as a login's end does: nearer than the ak screen's line alone
    says, and before it is every seat's word (`token_dead`)."""
    now = time.time() if now is None else now
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    for harness, record in sorted(token_out.items() if isinstance(token_out, dict) else ()):
        reason = token_warning(record)
        if (reason and not record.get("expired")
                and token_ends(record["mtime"]) - now <= logins.REMIND_WITHIN):
            notify.page(f"token:{harness}:{day}", f"{harness} worker token", reason)


def token_episode_restarted(answer, token_out, word_since):
    """The warning's new beginning where a replaced file restarted it, else None.

    The classifier ages an unchanged word from when it began, so a warning that arrives
    -- or a file that is replaced -- while the seat already reads `needs you` would
    otherwise keep the older age, and the new episode would never be seen to begin.
    """
    reason, begun = token_alert(token_dead(token_out))
    if reason is None or answer.get("reason") != reason:
        return None
    if (isinstance(begun, (int, float)) and not isinstance(begun, bool)
            and isinstance(word_since, (int, float)) and not isinstance(word_since, bool)
            and begun > word_since):
        return begun
    return None


def poll_worker_token(state, now=None):
    """Ask each declared worker token's `auth` verb, once a day, and keep the answers.

    The file's own date plus a year is the day it dies; the verb says `expires in N days`
    until then and `worker token expired` after it, and that line is what is kept here,
    per harness under `worker_tokens`.  A replaced file has a new date, which asks again
    at once rather than waiting out the day -- replacing the file is what ends the
    episode -- and so does the file's date passing, which is what begins it.  A verb that did not answer moves nothing at all, not even the throttle:
    the last real answer stands, as `auth_out` does.
    """
    now = time.time() if now is None else now
    kept, previous = {}, state.get("worker_tokens")
    previous = previous if isinstance(previous, dict) else {}
    for harness, block in sorted(token_files().items()):
        record = previous.get(harness)
        record = record if isinstance(record, dict) else {}
        try:
            mtime = (config.SECRETS / block["file"]).stat().st_mtime
            blank = not (config.SECRETS / block["file"]).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):   # a byte that is no text is no token either
            continue
        if blank:
            continue
        checked = record.get("checked_at")
        if (isinstance(checked, (int, float)) and not isinstance(checked, bool)
                and 0 <= now - checked < TOKEN_POLL_EVERY and record.get("mtime") == mtime
                and not checked < token_ends(mtime) <= now):
            kept[harness] = record
            continue
        ok, why = worker.auth_ok(harness)
        if ok is None:
            if record:
                kept[harness] = record
            continue
        found = re.search(r"expires in (\d+) days", why or "")
        expired = "worker token expired" in (why or "")
        days = int(found.group(1)) if found else None
        # `at` stands while the token is dead, so the word and its card keep one beginning
        # however many passes it lasts -- but any new file date ends the episode, even one
        # still dead: a replacement is a new episode, never the old one continued.
        continued = expired and record.get("expired") and record.get("mtime") == mtime
        since = record.get("at") if continued else (now if expired else None)
        kept[harness] = {"harness": harness, "remedy": block["remedy"], "at": since,
                         "checked_at": now, "mtime": mtime, "days": days,
                         "expired": expired, "why": why}
    if kept:
        state["worker_tokens"] = kept
    else:
        state.pop("worker_tokens", None)
    return kept


def worker_token_note(now=None):
    """The first declared token's `expires 2027-09-22 (in 142 days)` line for the `i` screen,
    or None where no declared token file exists to date."""
    for harness, block in sorted(token_files(shown=True).items()):
        try:
            mtime = (config.SECRETS / block["file"]).stat().st_mtime
            if not (config.SECRETS / block["file"]).read_text(encoding="utf-8").strip():
                continue
        except (OSError, UnicodeDecodeError):
            continue
        at = time.time() if now is None else now
        exp = token_ends(mtime)
        when = time.strftime("%Y-%m-%d", time.localtime(exp))
        if at >= exp:
            return f"{harness} worker token expired {when}"
        return f"{harness} worker token expires {when} (in {int((exp - at) // 86400)} days)"
    return None


TURN_SECS = 3 * 3600   # age of a seat fact worth checking; never a worker turn cap
# Screen captures for the seat rules are taken with attributes (`capture-pane -p -e`),
# so dim text can be told from typed text. A faint (SGR 2) span is a suggestion or
# placeholder, never a draft.
SGR_SEQ = re.compile(r"\x1b\[([0-9;]*)m")
SGR_ALL = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[ -/]*[@-~]")
PANE_LINES = 15         # how much of a pane's tail says what it is doing
STALL_WAIT = 180        # how long a stall line has to stand before anything is typed at all
NUDGE_EVERY = 180       # and at most one keystroke per seat in that many seconds
GIVE_UP = 3600          # an hour of it: the user is asked, once, and the nudging stops
PARKED_NUDGES = 2       # the stop hook's LIMIT: nudges for the same parked run, then a stop stands
# Unknown logout wording is still a reason to ask, never a reason to type `continue`.
LOGIN_HINT = re.compile(r"/login\b|\b(?:log[ -]?in|sign[ -]in|logged out|expired|revoked|"
                        r"unauthori[sz]ed|401|403)\b|"
                        r"\b(?:authentication|authorization) (?:failed|required)\b", re.I)
# `Error:` and `Tests failed:` alone can be final answers. Require a blocked operation.
TERMINAL_FAILURE = re.compile(r"\b(?:cannot|can't|unable to) (?:proceed|continue)\b|"
                              r"\b(?:session|connection|stream|transport)\b.*\b(?:closed|lost|terminated)\b|"
                              r"\bunexpected status [45]\d\d\b", re.I)


def owner_question(notice):
    """Only orchestrator decisions block recovery; watcher alerts have their own latches."""
    return bool(notice and notice["kind"] == "needs" and notice.get("watcher") is not True)


def gave_up(notice, sources=("stall:", "stuck:")):
    """Whether that is ak's alert of an error it gave up on (`tell_stall`). A safety check asks on."""
    return str(notice.get("source")).startswith(sources) and not any(
        words in notice["text"] for words in (SAFETY_REFUSAL, SAFETY_OFF))


def typed_past(notice):
    """Only an error ak typed past itself can be typed past."""
    return gave_up(notice, "stall:")


def holds_typing(name):
    """Only at rest would ak's line open a turn past an unanswered question."""
    if not owner_question(notify.last(name)):
        return False
    harness = seat_model(config.load(), name)[0]
    return not harness or _composer_open(harness, last_look(name, harness) or {})


def forget(session, *, resolve=True, acknowledge=True, opening=False, notice=None, unless=None):
    """Advance the generation, retracting only our alert when `notice` identifies it."""
    try:
        with state_lock():
            name = config.resolve_session(session) if resolve else session
            state = load_state()
            previous = state["seen_at"].get(name, 0)
            state["seen_at"][name] = max(time.time(), math.nextafter(previous, math.inf))
            last = notify.last(name)
            if last and unless and unless(last):
                return
            # the user is taking over the watcher's recovery, but from an alert that asks on
            theirs = opening and last and last.get("watcher") is True and not asks_on(name)
            if theirs:
                notice = last["text"]
            if not opening or not last or theirs:
                state["stalls"].pop(name, None)
                # ... and seat_account's give-up on a bare 429, kept in the seat's record
                if (seat_read(name).get("usage_refusal") or {}).get("told"):
                    seat_write(name, usage_refusal=None)
            if notice is not None:
                notify.clear(name, notice=notice)
            elif acknowledge:
                notify.clear(name)
            _write_state(state)
    except (config.Error, OSError, ValueError) as exc:
        if not terminal_mod.taken():
            print(f"WARN could not clear the stall record of {session}: {exc}", file=sys.stderr)


def seat_model(cfg, name):
    """(harness, provider) of the model in that seat, or (None, None) for a seat that is nobody's.

    A seat somebody made by hand with `tmux new` has no record saying what is in it, and
    nothing here types into a pane whose harness it cannot name.
    """
    try:
        selection = config.load_session(cfg, name, required=False)
        entry = config.model(cfg, selection["orchestrator"]) if selection else None
    except config.Error:
        return None, None
    return (entry["harness"], entry["provider"]) if entry else (None, None)


def _pane(session):
    """The tmux target a seat is read at and typed into: the pane a pass or step on it is bound
    to (`pinned`, `drafts_back`), or `=name:` -- that session exactly, and its current pane."""
    # So a look bound to no pane reads whichever window is selected.  A turn's own look is one
    # (`hook_look`'s `announce_state`): with a window the owner opened by hand in the seat's
    # session left selected, an answered turn's seat still read `working` in 3 of 3 runs, until
    # a tick, whose pass binds the seat to its harness's pane (`_harness_session`), read it
    # `idle` (measured 7 Dec 2026).  The owner, 7 Dec 2026, asked whether to leave a seat with
    # such a window as it is: "Leave it".
    return session.get("pane") or f"={session['name']}:"


def _harness_session(session):
    """That seat bound to its harness's pane (`orch.harness_pane`), when live and unbound."""
    if session.get("pane") or any(session.get(key) for key in orch.CLOSED):
        return session
    pane = orch.harness_pane(session["name"], orch.seat_socket(session))
    return dict(session, pane=pane) if pane else session


def _same_pane(session):
    """Whether a bound seat's pane is still its harness pane (`orch.harness_pane`)."""
    return (not session.get("pane")
            or orch.harness_pane(session["name"], orch.seat_socket(session)) == session["pane"])


def pinned(session):
    """That seat held to its harness's pane (`_harness_session`), by id: what is read and typed for
    one line goes to that pane, whichever pane the owner selects; as it was where tmux cannot say.
    With it, in the same ask, the pane's process (`pid`), where this ask has tmux say it: a
    harness started there since, respawned in place or its session made again within the second,
    runs under another, and so matches no mark of a line typed before (`type_at_prompt`)."""
    session = _harness_session(session)
    rc, out = orch.tmux_out("display-message", "-p", "-t", _pane(session),
                            "#{pane_id}\t#{pane_pid}", socket=orch.seat_socket(session))
    pane, _, pid = out.partition("\t")
    session = {key: value for key, value in session.items() if key != "pid"}
    if rc != 0 or not re.fullmatch(r"%[0-9]+", pane):
        return session
    return dict(session, pane=pane, **({"pid": int(pid)} if pid.isdigit() else {}))


def pane_text(session):
    """The whole pane: output above the tail must reset the quiet clock too."""
    return pane_capture(session) or ""


_PANE_TEXT = pane_text


def side_chat(harness, pane):
    """Whether that capture draws a side chat, over its seat's own chat or beside it."""
    side = screen(harness)["side"]
    return bool(side and side.fullmatch(strip_sgr(pane).split("\n", 1)[0].rstrip()))


def _side_by_side(harness, pane):
    """The seat's own chat and the side chat beside it, a capture each, or None where that pane
    draws no two.  A bar parts them on every row, in the column it has on the tabs' row; a draft
    can hold bars too, so each row is cut at the one nearest that column.  Each keeps the other's
    escapes, as tmux writes an attribute only where it changes.  The harness draws the one
    without the keys all faint, its prompt mark and a draft left in it too, and no placeholder:
    that one comes plain, so what stands in its composer reads as typed."""
    if not side_chat(harness, pane):
        return None
    chats, edge = ([], []), None
    for row in pane.splitlines():
        # where each bar stands: its place in the row, its column on the screen
        bars = [(bar.start(), terminal_mod.cells(strip_sgr(row[:bar.start()])))
                for bar in re.finditer("│", row)]
        if not bars:
            return None
        edge = bars[-1][1] if edge is None else edge
        at = min(bars, key=lambda bar: abs(bar[1] - edge))[0]
        own, side = row[:at], row[at + 1:]
        chats[0].append(own + "".join(SGR_ALL.findall(side)))
        chats[1].append("".join(SGR_ALL.findall(own)) + side)
    faint = screen(harness)["faint"]
    return ["\n".join(rows) if prompt_rows(_bright_drawn(rows, faint)) else strip_sgr("\n".join(rows))
            for rows in chats]


def pane_capture(session, *, timeout=None):
    """The whole pane, "" where it shows nothing, or None where tmux gives no capture.  Its first
    row keeps its indentation, which can be all that tells a dialog's choice from a draft."""
    extra = {} if timeout is None else {"timeout": timeout}
    return screen_of(_pane(session), socket=orch.seat_socket(session), **extra)


def screen_of(pane, *server, **how):
    """That pane's whole screen, colours kept, or None, as `orch.tmux_out` asks it.  Wrapped rows
    come joined, but none of a program on the alternate screen, which places each itself: one it
    paints wider than a window that just shrank counts as wrapped from then on (28 Dec 2026)."""
    def ask(rows, *then):
        return orch.tmux_out(*server, "capture-pane", "-p", "-e", rows, "-t", pane, *then,
                             rows=True, **how)

    rc, out = ask("-J", ";", "display-message", "-p", "-t", pane,
                  "<rows #{?alternate_on,#{pane_height},0}>")
    drawn, _, said = out.rpartition("\n")
    if rc == 0 and (full := re.fullmatch("<rows ([0-9]+)>", said)):
        out = drawn.rstrip()
        if drawn.count("\n") + 1 < int(full[1]):
            rc, out = ask("-N")
    return out if rc == 0 else None


def strip_sgr(text):
    """Plain text without attributes; dim and colour never change what was said."""
    return SGR_ALL.sub("", text)


def _sgr_codes(params):
    """The attribute codes of one SGR sequence's parameters; a bare `m` is a reset.

    Extended colours ride along as parameter runs -- `38;5;n`, `38;2;r;g;b` and
    their background `48` twins -- and come out whole, as that run's text: the `2`
    inside one names a colour, never faint.
    """
    params = params.split(";") if params else ["0"]
    i = 0
    while i < len(params):
        if params[i] in ("38", "48") and i + 1 < len(params) and params[i + 1] in ("5", "2"):
            size = 3 if params[i + 1] == "5" else 5
            yield ";".join(params[i:i + size])
            i += size
            continue
        if params[i].isdigit():
            yield int(params[i])
        i += 1


def _faint_runs(raw, state=(False, False), colours=()):
    """(that raw `-e` row's runs of text between its codes, each as (text, whether faint,
    whether reversed), the (faint, muted) state at its end), from that state at its start.
    Faint is SGR 2; muted is a foreground colour its harness draws only placeholders in
    (`[screen] faint`), which reads the same."""
    faint, muted, reverse = *state, False
    runs, at = [], 0
    for found in SGR_SEQ.finditer(raw):
        runs.append((raw[at:found.start()], faint or muted, reverse))
        for code in _sgr_codes(found.group(1)):
            faint = True if code == 2 else False if code in (0, 22) else faint
            reverse = True if code == 7 else False if code in (0, 27) else reverse
            if isinstance(code, str):
                muted = code in colours if code.startswith("38;") else muted
            elif code in (0, 39):
                muted = False
            elif 30 <= code <= 37 or 90 <= code <= 97:
                muted = str(code) in colours
        at = found.end()
    return [*runs, (raw[at:], faint or muted, reverse)], (faint, muted)


def _faint_drawn(raw, state=(False, False), colours=()):
    """(whether faint text is drawn in that raw `-e` row, the (faint, muted) state at its end),
    from that state at its start (`_faint_runs`): a code that turns either on and another that
    ends it before any visible text draws nothing faint."""
    runs, state = _faint_runs(raw, state, colours)
    return any(dim and text.strip() for text, dim, _ in runs), state


def _bright_drawn(raws, colours=()):
    """Each raw `-e` row as plain text, its faint text blanked in place so every character keeps
    its column (`len(row) == len(strip_sgr(raw))`), the state carried as `dim_rows` carries it:
    what is left is what was typed, a suggestion drawn on after it none of it, nor the cursor's
    cell, drawn reversed, on its first letter."""
    state, rows = (False, False), []
    for raw in raws:
        runs, state = _faint_runs(raw, state, colours)
        shown = [at for at, (text, _, _) in enumerate(runs) if strip_sgr(text).strip()]
        under = {at for at, after in zip(shown, shown[1:]) if runs[at][2] and runs[after][1]}
        rows.append("".join(" " * len(strip_sgr(text)) if dim or at in under else strip_sgr(text)
                            for at, (text, dim, _) in enumerate(runs)))
    return rows


def _bright_rows(raws, colours=()):
    """Each raw `-e` row as plain text, its faint text blanked (`_bright_drawn`), stripped."""
    return [row.strip() for row in _bright_drawn(raws, colours)]


def has_dim(line, colours=()):
    """Does that raw `-e` line draw faint text: a suggestion, never a draft.  `colours` are the
    ones its harness draws placeholders in (`[screen] faint`)."""
    return _faint_drawn(line, colours=colours)[0]


def dim_rows(raws, colours=()):
    """For each raw `-e` row, whether faint text is drawn in it.

    tmux writes an attribute once, where it starts, and carries it on to the rows under it
    until something ends it: a faint suggestion wrapped onto more rows has its SGR 2 on the
    first alone.  So faint is carried from row to row, as `in_colour` carries a colour.
    """
    state, dims = (False, False), []
    for raw in raws:
        drawn, state = _faint_drawn(raw, state, colours)
        dims.append(drawn)
    return dims


def _sgr_back(back, found):
    """The background colour carried past `found`, one `SGR_ALL` match, or `back` unchanged."""
    sgr = SGR_SEQ.fullmatch(found.group())
    for code in _sgr_codes(sgr.group(1)) if sgr else ():
        if isinstance(code, str):
            back = code if code.startswith("48;") else back
        elif code in (0, 49):
            back = None
        elif 40 <= code <= 47 or 100 <= code <= 107:
            back = code
    return back


def _shades(raws):
    """The background colour each raw `-e` row's first cell is drawn on, None the default one."""
    back, shades = None, []
    for raw in raws:
        first, pos, drawn = None, 0, False
        for found in [*SGR_ALL.finditer(raw), None]:
            if not drawn and raw[pos:found.start() if found else len(raw)]:
                first, drawn = back, True
            if found is None:
                break
            back, pos = _sgr_back(back, found), found.end()
        # a capture's last row can lose its blank cells and keep their codes
        shades.append(first if drawn else back if raw else None)
    return shades


def _shaded_composer(chrome, pane):
    """(rows of text showing, whether they are its whole draft, whether its lower edge shows) of
    a composer drawn as a block on a background of its own, or None where none is drawn.

    Its rows are the shaded ones from its prompt row down, whatever is typed on them.  Codex
    0.179.0 keeps its prompt mark at the block's left edge and what is typed right of it, and
    draws faint text there in two places alone: its placeholder, right after the mark of an
    empty composer, and a `↑` or `↓` at the right edge of a draft scrolled past its height.  So
    a draft beside faint text is not all on the screen, and a blank block with no placeholder is
    whole, a stray space or newline, only where its lower edge shows: cut off there, it can be
    the blank end of a draft.  A mark set in from that edge is typed text on a block whose prompt
    row is cut off, and a past transcript prompt's dim mark opens none.
    """
    if chrome["ruled"] or chrome["draft"]:
        return None
    raws = pane.splitlines()
    at, shades = next(iter(prompt_rows(raws)), None), _shades(raws)
    if at is None or shades[at] is None:
        return None
    bright = _bright_drawn(raws, chrome["faint"])
    mark = re.match(rf"\s*[{PROMPT}]", bright[at])
    end = next((row for row in range(at + 1, len(raws)) if shades[row] != shades[at]), len(raws))
    if not mark or len(_content_rows("\n".join(raws[end:]))) >= PANE_LINES:
        return None
    rows = [row.strip() for row in (bright[at][mark.end():], *bright[at + 1:end]) if row.strip()]
    closed = end < len(raws)
    if any(dim_rows(raws, chrome["faint"])[at:end]):
        whole = not rows and strip_sgr(raws[at])[mark.end():][1:2].strip() != ""
    else:
        whole = bool(rows) or closed
    return rows, whole and mark.end() == 1, closed


def _boxed(pane):
    """That `-e` capture with each row cut where a box drawn on it ends: where, after cells on
    another background, the background of its first cell comes back.  A composer drawn as a
    box on its own background (`[screen] boxed`) ends there, and what is drawn beside it, a
    sidebar, is none of it -- whatever columns its characters take."""
    back, rows = None, []
    for raw in pane.splitlines():
        first, away, cut, at = True, False, None, 0
        for found in [*SGR_ALL.finditer(raw), None]:
            if cut is None and raw[at:found.start() if found else len(raw)]:
                if first:
                    start, first = back, False
                elif back != start:
                    away = True
                elif away:
                    cut = at
            if found is None:
                break
            at = found.end()
            back = _sgr_back(back, found)
        rows.append(raw[:cut])
    return "\n".join(rows)


def in_colour(text):
    """Each line of that raw `-e` text with only what it draws in a colour of its own: tmux
    draws a colour once and carries it on to the lines under it until something ends it."""
    lines, colour = [], False
    for line in text.splitlines():
        shown = []
        for i, part in enumerate(SGR_SEQ.split(line)):
            if i % 2 == 0:
                part = strip_sgr(part)
                shown.append(part if colour else " " * len(part))
                continue
            params = [int(p) if p else 0 for p in part.split(";")]
            at = 0
            while at < len(params):
                if params[at] in (0, 39):
                    colour = False
                elif 30 <= params[at] <= 38 or 90 <= params[at] <= 97:
                    colour = True
                # `38;5;n`, `38;2;r;g;b` and their background `48` twins name a colour in their run
                at += {5: 3, 2: 5}.get(params[at + 1] if at + 1 < len(params) else None, 1) \
                    if params[at] in (38, 48) else 1
        lines.append(" ".join("".join(shown).split()))
    return lines


def _draft_text(plain, composer):
    """Typed, unsent text after the prompt mark, or "": a row read with its faint text blanked
    (`_bright_rows`), as a suggestion or placeholder is no draft."""
    # A quoted transcript (`● it said '❯ ...'`) is not a composer: only a line that
    # starts at the prompt holds a draft. The harness's own composer pattern names
    # its empty box and placeholders, so no list of them lives here: a line the
    # pattern fullmatches holds nothing the owner typed.
    found = re.match(rf"(?:│\s*)?([{PROMPT}])\s*(.*)$", plain)
    if found and found.group(2).strip():
        if composer is not None and composer.fullmatch(plain):
            return ""
        return " ".join(found.group(2).split())
    return ""


def _suggestion_line(raw, plain, colours=()):
    """Dim-only composer content: a suggestion or placeholder, treated as empty."""
    if not has_dim(raw, colours):
        return ""
    found = re.match(rf"(?:│\s*)?([{PROMPT}])\s*(.*)$", plain)
    if found and found.group(2).strip():
        return " ".join(found.group(2).split())[:160]
    return ""


def _content_rows(text):
    """The non-blank rows of a capture, raw and right-stripped.  A blank row can still change
    an attribute -- a faint suggestion's reset on the empty line of a draft -- and tmux carries
    one on until something ends it, so a blank row's codes go on at the head of the next row."""
    rows, carried = [], ""
    for line in text.splitlines():
        if strip_sgr(line).strip():
            rows.append(carried + line.rstrip())
            carried = ""
        else:
            carried += "".join(found.group(0) for found in SGR_SEQ.finditer(line))
    return rows


def pane_tail(text):
    """The last PANE_LINES of content; a TUI can leave blank space above its composer."""
    lines = _content_rows(text)
    return "\n".join(lines[-PANE_LINES:])


def _plain_lines(tail):
    """Stripped plain lines; `-e` attributes never make a blank line non-empty."""
    return [strip_sgr(line).strip() for line in tail.splitlines() if strip_sgr(line).strip()]


def content_lines(harness, tail):
    """Trim known bottom chrome, preserving newer output after an old error."""
    lines = _plain_lines(tail)
    # The composer box and key hints are chrome, not progress. Strip only known harness
    # chrome at the bottom; arbitrary output below an old error still means it has moved on.
    chrome = screen(harness)
    lines = lines[:chrome_below(chrome, [line for line in tail.splitlines()
                                         if strip_sgr(line).strip()])]
    while lines and chrome_line(chrome, lines[-1]):
        lines.pop()
    return lines


def prompt_rows(rows):
    """The rows a composer's prompt mark can open, bottom-most first: of those that open on a
    mark, only the ones whose mark sits furthest left.  A draft's wrapped or later rows are
    indented past its prompt mark, so a mark at the head of one is text, never the composer.
    Rows keep their leading spaces (raw or plain); plain stripped rows all sit at the left.
    """
    marks = {}
    for at, row in enumerate(rows):
        found = re.match(rf"\s*(?:│\s*)?([{PROMPT}])", strip_sgr(row).rstrip())
        if found:
            marks[at] = found.start(1)
    left = min(marks.values(), default=None)
    return [at for at in sorted(marks, reverse=True) if marks[at] == left]


def ruled_composer(chrome, rows):
    """(opening row, closing rule row) of the composer a ruled harness draws, else (None, None).

    It opens on the bottom-most prompt row whose first chrome row under it is a bare rule, so a
    user's status line under that rule is never the composer, even where it starts with a
    prompt mark.  The box's prompt row and rules start at the pane's left edge, with at most
    one space after `│`, and a draft's rows are indented farther.  Only that edge and inset
    are removed: `rows` keep their remaining leading spaces (raw or plain),
    and only rows at the left edge are its prompt row and its chrome: nothing typed -- a run
    of rule glyphs, `---`, a prompt mark -- is ever the box, and every row between is the
    composer's.  A box scrolled past its height can open on its top rule instead, where its
    harness counts the rows above there (`[screen] scrolled_top`): what it shows is its last
    rows.
    """
    # A box opened on such a rule, with no prompt row, read as no composer: six seats each held
    # an ending ak had typed there and never gave its Enter, every later one waiting behind
    # it.  The owner, 25 Nov 2026: "lots of sessions are not resuming … Find out the exact root
    # cause and make sure to build a sustainable fix, so this does not happen again."
    if not chrome["ruled"]:
        return None, None
    cells = [re.sub(r"^│\s?", "", strip_sgr(row)).rstrip() for row in rows]
    for at in range(len(cells) - 1, -1, -1):
        if re.match(rf"[{PROMPT}]", cells[at]) or _scrolled_top(chrome, rows[at]):
            end = next((row for row in range(at + 1, len(cells))
                        if not cells[row].startswith(" ") and chrome_line(chrome, cells[row])),
                       len(cells))
            if end < len(cells) and re.fullmatch(RULE, cells[end]):
                return at, end
    return None, None


def _scrolled_top(chrome, row):
    """Is that row a ruled box's top rule counting the rows above it (`[screen] scrolled_top`)?"""
    return bool(chrome["scrolled_top"] and chrome["scrolled_top"].fullmatch(
        re.sub(r"^│\s?", "", strip_sgr(row)).rstrip()))


def chrome_below(chrome, rows):
    """Where a ruled harness's composer begins in `rows`, its prompt row, else len(rows).

    From the composer's prompt row down to a footer on the bottom row nothing is output: the
    owner's unsent text, the closing rule and the chrome under it, a user's status line among
    it.  A bottom row that is no footer is newer output, as anywhere else, and leaves the rows
    as they are.
    """
    at, end = ruled_composer(chrome, rows)
    last = next((row for row in reversed(rows) if row.strip()), "")
    return at if end is not None and chrome_line(chrome, last) else len(rows)


def chrome_line(chrome, line):
    """Is that line the harness's composer or footer, rather than anything it said?"""
    plain = strip_sgr(line).strip()
    return bool(FOOTER.fullmatch(plain) or
                (chrome["footer"] and chrome["footer"].fullmatch(plain)) or
                (chrome["composer"] and chrome["composer"].fullmatch(plain)))


def output_line(lines):
    """The latest logical output line (-J joins wraps), excluding prompt text and quotes."""
    if not lines or re.match(rf"(?:│\s*)?[>{PROMPT}]", lines[-1]):
        return ""
    return re.sub(r'''`[^`]*`|"[^"]*"|“[^”]*”|(?<!\w)'[^']*'(?!\w)''', "", lines[-1])


def progress_output(harness, pane):
    """Comparable output, without composer input, footer repainting or terminal wrapping."""
    lines = content_lines(harness, pane)
    return " ".join(" ".join(line for line in lines
                            if not re.match(rf"(?:│\s*)?[>{PROMPT}]", line)).split())


def recorded_error(harness, name, words=False):
    """The error that seat's harness recorded as its conversation's last event, "" where it
    recorded none there, or None where it keeps no record to read, and only then is its screen.
    With `words`, what its failed-turn hook says of that error (`Harness.error_words`).

    A screen's last rows cannot tell a model's answer quoting an error from the harness's own
    notice, nor a wrapped error from two rows; the record the harness writes down can, since a
    model's answer is never one of its error entries.
    """
    record = config.session_record(name) if name else None
    plugin = orch.harness_plugin(harness)
    if not record or not plugin.keeps_errors:
        return None
    cwd = record.get("cwd")
    try:
        read = plugin.error_words if words else plugin.error
        return read(record, cwd, plugin.conversation(record, cwd))
    except OSError:
        return None


def recorded_error_at(harness, name):
    """(error, when) from the same error entry `recorded_error` reads: `when` is None where no
    error ends the record, the record names no moment, or the harness keeps no record to read."""
    record = config.session_record(name) if name else None
    plugin = orch.harness_plugin(harness)
    if not record or not plugin.keeps_errors:
        return None, None
    cwd = record.get("cwd")
    try:
        return plugin.error_at(record, cwd, plugin.conversation(record, cwd))
    except OSError:
        return None, None


def turned_since(harness, name, notice, *given_up):
    """Whether that seat's record shows a turn later than the one ak told its owner of, in any of those stalls or
    in the notice that stands, which outlasts them where a pass read that turn first.  A safety check's asks on
    (`heard`), and a record that cannot be read shows none."""
    told = [each["told"] for each in given_up if each.get("told") and "heard" not in each]
    if notice and gave_up(notice):
        told.append(_stamp(notice.get("time")) or 0)
    if not harness or not told:
        return False
    error, ended = recorded_error_at(harness, name)
    return error == "" or ended is not None and ended > max(told)


def recorded_refusal_at(harness, name):
    """(began, ended) of a conversation ending on a refusal step after its last owner step, or
    None where the plugin does not say or the conversation does not end on one."""
    record = config.session_record(name) if name else None
    if not record:
        return None
    plugin = orch.harness_plugin(harness)
    cwd = record.get("cwd")
    try:
        return plugin.refused_at(record, cwd, plugin.conversation(record, cwd))
    except OSError:
        return None


def limit_ended(harness, name):
    """When that seat's harness ended its latest turn for a spent subscription -- told the model
    to wrap up, so it stopped without a refusal -- on a job its plan does not prove done; None
    where it did not."""
    from . import plan as plan_mod
    record = config.session_record(name) if name else None
    if not record:
        return False
    plugin = orch.harness_plugin(harness)
    cwd = record.get("cwd")
    try:
        at = plugin.wrapped_up(record, cwd, plugin.conversation(record, cwd))
    except OSError:
        return None
    return at if at is not None and not plan_mod.finished(name) else None


def interrupted_at(harness, name, record=None):
    """When the owner interrupted that seat's turn, as its harness recorded it -- a turn's end it
    reports by no hook -- or None where it recorded none or keeps no record to read.  Read on
    `record` where given (`between_turns`'s), else on the seat's own."""
    record = record or (config.session_record(name) if name else None)
    if not record:
        return None
    plugin = orch.harness_plugin(harness)
    cwd = record.get("cwd")
    try:
        return plugin.interrupted(record, cwd, plugin.conversation(record, cwd))
    except OSError:
        return None


def seat_fact(name, harness, record=None):
    """That seat's hook fact, or the question card its harness recorded since, as the fact that
    card's going up or settling writes: a card no hook of the seat's launch hears, in a
    conversation the harness opened after it, still blocks it, and its settling still ends that.
    A fact naming its `conversation` can be heard late (`looker.record`): the newest card of that
    same conversation stands against it, another's only as against any fact.
    With either, the forms its launch lists open in tabs it left (`aside`).
    Read on `record` as `interrupted_at` reads it."""
    fact = hook_facts(name)
    record = (record or config.session_record(name)) if harness else None
    if not record:
        return fact
    plugin, cwd = orch.harness_plugin(harness), record.get("cwd")
    try:
        card, every = plugin.card(record, cwd), plugin.forms(record, cwd, "every") or ()
    except OSError:
        return fact
    standing = _stamp(fact.get("at"))
    if card and (standing is None or card["at"] > standing
            or fact.get("conversation") and fact["conversation"] == plugin.conversation(record, cwd)
            or hook_state(harness, card)[1] in marked_events(harness, "current")
            and hook_state(harness, fact)[1] in marked_events(harness, "queued")):
        fact = {"session": name, **card}
    left = [form for form in every if isinstance(form, dict) and form.get("id") not in _question_ids(card)]
    return {**fact, "aside": {"question_ids": [form.get("id") for form in left], "forms": left}} if left else fact


def follow_model(cfg, name, asked=None):
    """Make the model that seat's harness last recorded its orchestrator:
    `/model` typed inside a seat moves its row and its `models` page as a move there would,
    nothing restarted (the owner's word of 20 Oct 2026).  Only a record made since the harness
    in the seat was launched counts (`launched` in its record, written once it is up), or since
    the last line of a move in place went in (`switched`), and none while one is still owed, so
    a move there is not undone by the old model's last record; a seat launched before launches
    were written down counts every record.  The model is the configured entry running it on
    that harness, the seat's own first, at the effort recorded where one does, and
    `/effort` typed inside moves that entry's orchestrator effort in the seat's record, its
    builds and reviews where they stood.  A model no entry the config can run runs on that
    harness is added to the config and becomes the seat's (_taken_in, asking its harness's
    listings only for the watch's pass, which `asked` holds: a look waits on none): "Add
    it to AK's models", the owner's word of 12 Nov 2026.  A model neither run nor added, a seat
    on its harness's own model, a record that cannot be read, or an effort it records none of or
    its model does not take leaves the record as it is."""
    try:
        record = config.load_session(cfg, name, required=False)
        entry = record and config.model(cfg, record["orchestrator"])
    except config.Error:
        return
    live = seat_read(name)
    if (not entry or entry["model"] in ("", config.DEFAULT_MODEL)
            or any(owed.get("switch") for owed in live.get("owed_lines") or ())):
        return
    plugin, cwd = orch.harness_plugin(entry["harness"]), record.get("cwd")
    held = config.model(config.at_efforts(cfg, record), record["orchestrator"])
    try:
        conversation = plugin.conversation(record, cwd)
        if plugin.still_runs(record, cwd, conversation, held["model"], held.get("effort")):
            return
        ran = plugin.running(record, cwd, conversation)
    except OSError:
        return
    since = [at for at in (_stamp(record.get("launched")), _stamp(live.get("switched")))
             if at is not None]
    if not ran or since and not (ran[2] or 0) > max(since):
        return
    kept = record["orchestrator"]
    at = config.at_efforts(cfg, record)
    found = config.running(cfg, entry["harness"], ran[0])
    for each in config.offered(cfg):
        if each not in found:
            try:
                other = config.model(at, each)
            except config.Error:
                continue
            if other["harness"] == entry["harness"] and plugin.same_model(other, ran[0], ran[1]):
                found.append(each)
    try:
        runs = sorted(found, key=lambda each: each != kept) or _taken_in(cfg, entry, ran, asked)
    except (config.Error, OSError):     # an add that failed: the record stays
        return
    if not runs:
        return
    models = config.at_efforts(cfg, record)["models"] if not found else at["models"]
    chosen = next((each for each in runs
                   if models[each].get("effort") == ran[1]
                   or plugin.same_model(models[each], ran[0], ran[1])), runs[0])
    if chosen != kept:
        config.update_session(name, orchestrator=chosen)
    if (not plugin.same_model(models[chosen], ran[0], ran[1])
            and ran[1] != models[chosen]["effort"] and ran[1] in config.efforts(
                entry["harness"], ran[0], config.catalog_held)):  # a look waits on no listing
        config.change_efforts(name, lambda data: config.orchestrating_at(
            cfg["models"], data, chosen, ran[1]))


def _taken_in(cfg, left, ran, asked):
    """[name] of the entry made for the model a seat's harness recorded (`ran`, as follow_model
    reads it) where no entry of `cfg` runs it there, as `add a subscription` makes one: on the
    harness of `left`, the entry the seat leaves, at the effort recorded where the model takes
    it, else the last it takes, named from its label, and added to the file and to `cfg`
    (config.add_model).  Its provider is that of `left`, with the mode of `left` where it has
    one; for a harness that runs any provider it logs in to, the one the id names,
    `<provider>/<model>` as such a harness records it.  Another provider than that of `left`
    only a pass adds, where the harness lists it with a mode (config.listed_providers, once at
    most into `asked` however long the pass runs), taken in as `add` takes it (config.take_in):
    a login's mode is what its harness says, never what a table that came with another
    harness's login says.  [] for an id that names no provider, or another a look meets or its
    harness lists with no mode or not at all; a model neither its listing as held nor its
    `[catalog]` table names, nor, for a pass, its listing as the pass asked it (config.catalog),
    once at most into `asked`, as an id recorded for an error or a fallback.  Error or OSError
    where the add fails, for its caller to say or pass over."""
    harness, provider, row = left["harness"], left["provider"], None
    if harness in config.provider_hosts():
        provider, named_one, _ = ran[0].partition("/")
        if not named_one:
            return []
        if provider != left["provider"]:
            rows = [] if asked is None else _asked(     # a look waits on no listing
                asked, (harness, "providers"), lambda: config.listed_providers(harness))
            row = next((row for row in rows if row[0] == provider and row[2]), None)
            if row is None:
                return []

    def named(models):
        return next((model for model in models if model["id"] == ran[0]), None)
    # the table too, which a held listing answers without: an id only it names (Muse's
    # `-contributor` ones) is added however much is held, and asks nothing
    models = config.catalog_held(harness, cfg) + config.catalog_table(harness)
    if asked is not None and named(models) is None:
        models = _asked(asked, (harness, "models"), lambda: config.catalog(harness, cfg))
    listed = named(models)
    if listed is None:
        return []
    levels = config.efforts(harness, ran[0], lambda _: models)
    label = config.model_label(harness, ran[0], listed["label"])   # a table row's as any screen's
    entry = config.model_entry(harness, ran[0], label, provider=provider,
                               effort=ran[1] if ran[1] in levels else levels[-1],
                               **{key: left[key] for key in ("mode",) if key in left and not row})
    return [config.add_model(cfg, entry, label, row)]


def _asked(asked, key, ask):
    """What `ask()` answers, asked once at most into `asked` ({key: answer}); [] for an Error."""
    if key not in asked:
        try:
            asked[key] = ask()
        except config.Error:
            asked[key] = []
    return asked[key]


def cancelled(harness, name, pane, record=None):
    """Did the owner cancel that seat's turn before any answer?  Its harness records nothing
    then and sends no hook, so its record is that of a turn not yet answered; but it puts the
    prompt back in the composer, word for word, where a turn that runs leaves none.  Read on
    `record` as `interrupted_at` reads it."""
    record = record or (config.session_record(name) if name else None)
    if not record or not pane:
        return False
    plugin = orch.harness_plugin(harness)
    cwd = record.get("cwd")
    try:
        asked = plugin.unanswered(record, cwd, plugin.conversation(record, cwd))
    except OSError:
        return False
    return bool(asked) and composer_draft(harness, pane) == re.sub(r"\s+", "", asked["text"])


def auth_expired_on(harness, tail, name=None):
    """Match a harness's terminal auth message, including wrapped lines, never quoted prose.

    Where that seat's harness keeps a record, the error it recorded last is read instead, in
    the same words, anywhere in it: a record holds no prose to quote.
    """
    wrapper = (config.manifest(harness).get("auth") or {}).get("wrapper")
    said = recorded_error(harness, name)
    if said is not None:
        found = re.search(wrapper, said, re.I) if wrapper else None
        return next((mark for mark in auth_expiry(harness)[2] if says(said, mark)),
                    found.group(0) if found else None)
    lines = content_lines(harness, tail)
    # A capacity error can accompany a logout; auth still wins over resuming that error.
    while lines and any(mark.lower() in lines[-1].lower() for mark in stalls(harness)):
        if any(mark.lower() in lines[-1].lower() for mark in auth_expiry(harness)[2]):
            break
        lines = content_lines(harness, "\n".join(lines[:-1]))
    for mark in auth_expiry(harness)[2]:
        for start in range(len(lines)):
            text = " ".join(" ".join(lines[start:]).split())
            if re.fullmatch(r"(?:[●■⎿✕!]\s*)?(?:Error:\s*)?" + re.escape(mark) +
                            r"(?:, url: https?://\S+)?", text, re.I):
                return mark
    # A harness whose own auth wrapper precedes arbitrary 401/403 server text declares that
    # wrapper as `[auth] wrapper` in its manifest: matching a particular server message misses
    # real expired/revoked tokens and even new wording.
    if wrapper:
        found = re.search(wrapper, output_line(lines), re.I)
        if found:
            return found.group(0)
    return None


def error_said(harness, lines):
    """A seat's error, as its harness drew it.

    The last line is the error line.  One that names no failure of its own -- `Goal stalled`,
    `Error ID: ...` -- is read with the line above it only where the harness drew that line as
    its own error (`[stall] error_marks`); nothing else above is read, so a word in the model's
    answer is never the provider's.  Nor is a last line drawn behind another mark, as Codex
    draws its answer behind `•`: it says none, and a stall there is only typed at.
    """
    marks = _words(harness, "stall", "error_marks")
    if lines and marks and re.match(r"[^\w\s]\s", lines[-1]) and not lines[-1].startswith(marks):
        return ""
    if (len(lines) > 1 and orch.harness_plugin(harness).failure(lines[-1])[0] is None
            and lines[-2].startswith(marks)):
        return "\n".join(lines[-2:])
    return lines[-1] if lines else ""


def failed_on(harness, lines, name=None):
    """What a seat's error says, read as a worker turn's failure is: (outcome, word).

    The error its harness recorded where it keeps a record, else the error line `lines` end on.
    """
    said = recorded_error(harness, name)
    said = (error_said(harness, lines) if lines else "") if said is None else said
    return orch.harness_plugin(harness).failure(said)


def stalled_on(harness, pane, session, log, *, recorded=...):
    """The stall signature that pane is showing, or None: it is working, or it is not ours.

    A harness that draws its own notices in colour and the model's answer in the terminal's
    own (`[stall] coloured`) says a stall word only on a line wholly in colour, where the pane
    has attributes -- the whole pane, as a colour drawn above its tail can still be on its last
    line -- since the answer styles a span of its own in colour too.  Where the pane has none,
    its own line begins with the stall word, behind whatever mark it is drawn with: the
    model's sentence about one names it further on.

    None of that is guessed where the seat's harness keeps a record: the error it recorded
    last is the stall whatever it says, since the harness wrote that the turn failed, named by
    the word `failure` reads it by, else its stall word, else its own words on one line; no
    error there is none.
    """
    said = recorded_error(harness, session) if recorded is ... else recorded
    if said is not None:
        return (orch.harness_plugin(harness).failure(said)[1]
                or next((mark for mark in stalls(harness) if says(said, mark)), None)
                or " ".join(said.split()) or None)
    lines = content_lines(harness, pane_tail(pane))
    last = lines[-1] if lines else ""
    block = config.manifest(harness).get("stall")
    coloured = isinstance(block, dict) and block.get("coloured") is True
    if lines and coloured and SGR_SEQ.search(pane):
        drawn = [shown for raw, shown in zip(pane.splitlines(), in_colour(pane))
                 if strip_sgr(raw).strip()]      # the rows pane_tail keeps, in its order
        if drawn[-PANE_LINES:][len(lines) - 1] != " ".join(last.split()):
            last = ""
    elif coloured:
        said = re.sub(r"^[^\w\s]+\s*", "", last).lower()
        if not any(said.startswith(mark.lower()) for mark in stalls(harness)):
            last = ""
    if not any(says(last, mark) for mark in stalls(harness)):
        mark = next((mark for line in reversed(lines[:-1]) for mark in stalls(harness)
                     if says(line, mark)), None)
        if mark:
            log(f"{session}: ignored {mark!r}; newer line {lines[-1]!r} is not known chrome")
        return None
    # Quota and goal text can coexist. The quota policy must run before goal resume.
    outcome, word = failed_on(harness, lines)
    return (word if outcome in (SPENT, LIMITED)
            else next(mark for mark in stalls(harness) if says(last, mark)))


def stall_mark(harness, pane, name, log, *, recorded=...):
    """The stall the tick types that seat back past (`health`), or None.  An error that may be
    a login is none: it takes the quiet path, and nothing types past it."""
    said = recorded_error(harness, name) if recorded is ... else recorded
    if said is None and side_chat(harness, pane):
        return None     # no record of main's error, and the words on screen may be another chat's
    text = output_line(content_lines(harness, pane_tail(pane))) if said is None else said
    return None if LOGIN_HINT.search(text) else stalled_on(harness, pane, name, log, recorded=said)


def _turn_failure(harness, name, pane, failed_fact=None, *, recorded=...):
    """The error that seat's last turn ended on, its kind, and what starts it again: its
    harness's error record where its plugin keeps one (`recorded_error`), else `failed_fact`,
    else the stall its screen ends on."""
    lines = content_lines(harness, pane_tail(pane))
    line = recorded_error(harness, name) if recorded is ... else recorded
    line = failed_fact if line is None else line
    if line is None:
        line = output_line(lines)
        # The pane and not the line: its colours say whose words they are.  What it ignores
        # is health()'s to log, as before.
        mark = stalled_on(harness, pane, name, lambda _: None, recorded=recorded) if line else None
        if mark:
            # A bare trailer (`Goal stalled`) is told apart, and dated, by the error line
            # above it.
            line = error_said(harness, lines[:-1] + [line])
        return line, failed_on(harness, [line])[0] if mark else None, line
    # What starts it again is still the screen's to say: no record holds a goal's trailer.
    return line, orch.harness_plugin(harness).failure(line)[0], error_said(harness, lines)


def _stuck_text(text):
    return bool(LOGIN_HINT.search(text) or TERMINAL_FAILURE.search(text))


def stuck_on(harness, tail, name=None):
    """Login trouble or a blocked operation, not a test summary or an error above progress.

    In the error that seat's harness recorded last, where it keeps a record.
    """
    said = recorded_error(harness, name)
    return _stuck_text(output_line(content_lines(harness, tail)) if said is None else said)


# --- what a live seat is doing ----------------------------------------------
# A seat that is alive and has said nothing with `ak notify` is still saying something.  Where a
# harness has lifecycle hooks -- `adapters/<h>.sh hooks` installs them -- they say when a turn
# began, when it ended and when a question went up, and the hook writes that one fact for the
# seat named in its own $AGENTKIT_SESSION.  Where it has none, its manifest's screen rules read
# the bottom of the pane instead.  Both go through classify(), which is a function of persisted
# facts alone, so the menu, `ak orch list`, the status bar and a watch tick all say
# the same word with the same `since`.  Observation is never acknowledgement: nothing here opens
# a seat, answers a notice or types into one.


def _screen_rows(tail):
    """(raw, plain) non-blank rows of that tail."""
    raw_lines = _content_rows(tail)
    return raw_lines, [strip_sgr(line).strip() for line in raw_lines]


def screen_rule(harness, pane):
    """(rule, evidence line) of the first adapter rule that matches the bottom of that pane, else
    (None, ""): the rule itself, as two rules may share an id.

    A fix here adds no fallback for a shape it did not set out to read and reads only the rows
    the code it replaces read: every such fallback, and every reach further up the pane, misread
    another real screen.  It is proven on a pane captured from a real, renamed seat, not only a
    hand-drawn fixture.

    Rules are read in file order and the first match wins, which is why every manifest puts its
    dialog rules before its working rules, its draft rule before its prompt rule, and its
    at-the-prompt rule last: a TUI still draws the composer it drew when the turn ended while
    the next turn is running.  Only the bottom of the pane is read, its last PANE_LINES rows and
    above them only a composer the harness always draws whole and a `whole` rule's `rows`, never
    the scrolled viewport, and a dialog rule has to name the pair of controls a real dialog shows,
    so transcript text quoting a prompt cannot fake one.  A composer whose only content is dim --
    a suggestion or placeholder -- is empty; one holding bright text is a draft.  The draft and
    suggestion rules are read out of the manifest like every other rule: their `lines` bound the
    window, their `none` marks skip them (a turn in flight owns the composer), and `at_composer`
    keeps them at the composer -- only the bottom-most prompt-marked line counts where the
    line right under it and the pane's last line are chrome, one with its own rule right
    under it first, so a transcript echoing a past turn above newer output can never read as
    one, while whatever the harness draws between its composer and its footer, a user's
    status line, never hides it or reads as it, even where it starts with a prompt mark.
    """
    tail = pane_tail(pane)
    raw_lines, lines = _screen_rows(tail)
    if not lines:
        return None, ""
    chrome = screen(harness)

    def drawn_rule(row):
        # a bare rule, or a rule the harness's own chrome names, as one carrying a session's name
        return bool(re.fullmatch(RULE, row) or (row[:1] in "─━═" and chrome_line(chrome, row)))

    # A view the harness has scrolled up from its live bottom shows none of what a rule reads
    # there -- a dialog's controls, the composer, a turn's spinner -- however much of it the rows
    # left look like one: it reads nothing, and what the hooks said stands (`[screen] away`).
    # The mark sits on the row right above the bottom rule, over a transcript row a tray could
    # take for its own, so it is read before any tray is left out; that row is never the
    # composer's, so a draft quoting the mark stays a draft.
    if (chrome["away"] and len(lines) > 1 and drawn_rule(lines[-1])
            and chrome["away"].search(lines[-2])
            and ruled_composer(chrome, raw_lines)[1] != len(lines) - 1):
        return None, ""
    # A tray the harness draws under its footer, or between its composer and its footer, is
    # neither: left out, every rule reads the rows it reads where none is drawn, and never
    # further up the transcript.
    if chrome["tray"]:
        at = len(lines)
        while at > 1 and chrome["tray"].fullmatch(lines[at - 1]):
            at -= 1
        if at < len(lines) and chrome_line(chrome, lines[at - 1]):
            raw_lines, lines = raw_lines[:at], lines[:at]
    if chrome["tray"] and chrome_line(chrome, lines[-1]):
        at = len(lines) - 1
        while at and chrome["tray"].fullmatch(lines[at - 1]):
            at -= 1
        raw_lines, lines = raw_lines[:at] + raw_lines[-1:], lines[:at] + lines[-1:]
    # A rule right under a row drawn at the left edge, or one space in, is that row's frame, not a
    # newer line: Claude Code 2.1.291 closes AskUserQuestion's footer with one, and read as the
    # newest line it hid every question, which then read as answered; 2.1.325 closes a tool's
    # permission prompt with one, its hint one space in, when a background agent asks after the
    # turn's Stop (a seat read working for 16 hours, 15 Nov 2026).  In a renamed session -- every
    # seat -- that rule carries the session's name, which the adapter's composer pattern knows,
    # and frames the row above it at any indent: 2.1.341 indents each dialog's hint one to three
    # columns (a question read working for 18 hours, 11 Dec 2026).
    # A draft never sits there: its first row is prompt-marked and the rest are indented farther,
    # under that mark, or inside a box's edge, and its box closes on a bare rule, the session's
    # name on its top one, so what is typed stays a draft.
    # The composer's rules read this same row, so a dialog whose hint no rule names is never the
    # composer, and what the hooks said of it stands: 2.1.358 ends a question taking several
    # answers on `space to toggle`, and each read as answered (24 Dec 2026).
    newest = lines[-1]
    if chrome["ruled"] and len(lines) > 1 and drawn_rule(newest):
        above = strip_sgr(raw_lines[-2]).rstrip()
        above = above.removeprefix(" ") if re.fullmatch(RULE, newest) else above.lstrip()
        if (above and not above[0].isspace() and above[0] not in "│┃║"
                and not re.match(rf"[>{PROMPT}]", above) and not drawn_rule(above.strip())):
            newest = lines[-2]
    bright_lines = whole_raws = whole_plain = None
    for rule in chrome["rules"]:
        region = lines[-rule["lines"]:]
        raws = raw_lines[-rule["lines"]:]
        # marks read their rows as drawn, indented or from the left edge, so a dialog's
        # indented controls are not a reply's rows quoting them
        together = "\n".join(strip_sgr(raw).rstrip() for raw in raws)
        low = together.lower()
        # a `whole` rule's rows read every content row of the capture this was handed, as drawn,
        # and bind it before anything else of it is read, a composer rule's too
        if rule["whole"] and whole_raws is None:
            whole_raws = _content_rows(pane)
            whole_plain = "\n".join(strip_sgr(raw).rstrip() for raw in whole_raws)
        read = rule["rows"] and rule["rows"].search(whole_plain if rule["whole"] else together)
        if rule["whole"]:
            if not read:
                continue
            if rule["raw_rows"]:
                start = whole_plain.count("\n", 0, read.start())
                end = whole_plain.count("\n", 0, max(read.start(), read.end() - 1)) + 1
                if not rule["raw_rows"].search("\n".join(whole_raws[start:end])):
                    continue
        if rule["id"] in ("prompt.draft", "prompt.suggestion"):
            if rule["none"] and any(mark in low for mark in rule["none"]):
                continue
            prompt = rf"(?:│\s*)?[{PROMPT}]"
            marked = prompt_rows(raws)
            end = None
            if rule["chrome"] and chrome["ruled"]:
                # Its composer is the box `ruled_composer` finds in the rule's own rows, every
                # row of it down to its closing rule, under the footer at the pane's bottom --
                # or, with none drawn, a prompt row right on that bottom.  A draft taller than
                # the rule's rows goes on above them in rows indented under its prompt row, so
                # it is read up through those to that row, however tall: in the rows read, or
                # above them where the harness always draws its box whole (`[screen] scrolls`).
                rows = (_content_rows(pane)[:-PANE_LINES] if chrome["scrolls"] else []) + raw_lines
                top = len(rows) - len(region)
                while top and strip_sgr(rows[top])[:1].isspace():
                    top -= 1
                raws = rows[top:]
                region = [strip_sgr(row).strip() for row in raws]
                at, end = ruled_composer(chrome, raws)
                if at is not None and not chrome_line(chrome, newest):
                    at = None
                elif at is None and re.match(prompt, region[-1]):
                    at, end = len(region) - 1, len(region)
                marked = [] if at is None else [at]
            elif rule["chrome"]:
                # The composer's own rule sits right under it and the footer at the bottom;
                # what the harness draws between them, a user's status line, is not the draft
                # even where it starts with a prompt mark, over a line that reads like chrome:
                # a line without a rule under it, a composer drawn right on the footer, counts
                # only under no composer with its own rule, and never where the manifest says
                # its composer always has one.
                # A draft a wrap or a newline took past its prompt row goes on in rows indented
                # under it, a mark at the head of one its text, down to that chrome, as
                # `_composer_rows` reads it, or to where the background it is drawn on ends.
                shades = _shades(raws)

                def under(index):
                    for row in range(index + 1, len(region)):
                        if (chrome_line(chrome, region[row])
                                or shades[index] is not None and shades[row] != shades[index]):
                            return row
                        if not strip_sgr(raws[row])[:1].isspace():
                            return None
                    return None
                marked = [index for index in marked if index + 1 == len(region)
                          or (under(index) is not None and chrome_line(chrome, region[-1]))]
                marked = [index for index in marked if index + 1 < len(region)
                          and re.fullmatch(RULE, region[index + 1])] or [
                              index for index in marked
                              if index + 1 == len(region) or not chrome["ruled"]]
                end = None if not marked or marked[0] + 1 == len(region) else under(marked[0])
            at = next(iter(marked), None)
            if at is None:
                continue
            end = at + 1 if end is None else end
            if rule["id"] == "prompt.draft":
                draft = " ".join(_composer_parts(chrome, raws, region, at, end))
                if draft:
                    return rule, draft[:160]
            elif _suggestion_line(raws[at], region[at], chrome["faint"]):
                return rule, region[at][:160]
            continue
        # a row pattern reads its rows as drawn, indented or from the left edge; at a composer
        # holding nothing, faint or muted hint text is blanked so its prompt mark still reads
        if rule["row"] and rule["chrome"] and rule["state"] == "at_prompt" and bright_lines is None:
            bright_lines = ([row.rstrip() for row in _bright_drawn(raw_lines, chrome["faint"])]
                            if composer_draft(harness, tail) == "" else [])
        brights = (bright_lines[-rule["lines"]:] if rule["row"] and rule["chrome"]
                   and rule["state"] == "at_prompt" and bright_lines else None)
        drawn = [line for at, (raw, line) in enumerate(zip(raws, region))
                 if rule["row"] and (
                     rule["row"].search(strip_sgr(raw).rstrip())
                     or brights is not None
                     and not (chrome["scrolled"]
                              and chrome["scrolled"].search(strip_sgr(raw).rstrip()))
                     and rule["row"].search(brights[at]))]
        if ((rule["all"] and not all(mark in low for mark in rule["all"]))
                or (rule["any"] and not any(mark in low for mark in rule["any"]))
                or (rule["none"] and any(mark in low for mark in rule["none"]))
                or (rule["row"] and not drawn)
                or (rule["rows"] and not read)
                or (not rule["whole"] and rule["raw_rows"]
                    and not rule["raw_rows"].search("\n".join(raws)))
                or (rule["newest"] and not rule["newest"].search(newest))
                or (rule["chrome"] and not chrome_line(chrome, newest))):
            continue
        marks = rule["all"] + rule["any"]
        # what a `whole` rule read above the tail nothing else names: the first row it matched
        evidence = read.group().split("\n", 1)[0].strip() if rule["whole"] else next(
            (line for line in reversed(region) if any(mark in line.lower() for mark in marks)),
            (drawn or [newest])[-1])
        if rule["state"] == "draft" and (chrome["draft"] or rule["chrome"]):
            # the chrome or a row told the draft apart, but the owner reads its words: what the
            # composer the rule reads at or the manifest finds holds, read as a typed line's
            # delivery reads it
            parts = _composer_rows(harness, tail)
            # The rule found a draft, but a full tail can leave its prompt above the read.
            if (parts is None and rule["chrome"] and rule["row"]
                    and len(raw_lines) >= PANE_LINES):
                parts = _cropped_composer_rows(harness, tail)
            evidence = " ".join(parts or ()) or evidence
        return rule, evidence[:160]
    return None, ""


def screen_state(harness, pane):
    """(state, rule id, evidence line) of the rule `screen_rule` reads, else (None, "", "")."""
    rule, evidence = screen_rule(harness, pane)
    return (rule["state"], rule["id"], evidence) if rule else (None, "", "")


def login_ended(name, harness, pane):
    """Whether that seat's last turn failed as its login ended, or that login is still out though
    a prompt went in since: its own (`seat_account`), or its provider's only one (`record_auth`)."""
    return bool(auth_expired_on(harness, pane_tail(pane), name)
                or (seat_read(name).get("usage_wait") or {}).get("signed_out")
                or logged_out(harness, load_state().get("auth_out"))
                and not several_logins(cfg := config.load(), seat_model(cfg, name)[1]))


def login_chooser(harness, pane):
    """Whether that pane is its harness's own sign-in dialog, drawn where its composer was: no
    question of a turn's, and no text typed there to lose."""
    return screen_state(harness, pane)[0] == "asking" and bool(auth_expired_on(harness, pane_tail(pane)))


def _rule_key(harness, rule):
    """Stable identity of one screen rule of `harness`, shared by `classify` and `dismiss`."""
    return hashlib.sha256(json.dumps([harness, {
        k: [v.pattern, v.flags] if isinstance(v, re.Pattern) else v for k, v in rule.items()
    }], sort_keys=True).encode()).hexdigest()[:16]


def _question_ids(raw):
    ids = raw.get("question_ids") if isinstance(raw, dict) else raw
    return list(dict.fromkeys(qid for qid in ids if isinstance(qid, str) and qid)) if isinstance(ids, list) else []


def _confirmed_ids(fact, seen):
    seen = set(seen)
    return [qid for qid in _question_ids(fact) if qid in seen]


def _open_form(fact, seen, when):
    """(text, since, identity) of the first form `fact` still lists among `seen`, else None.
    Only a complete list can prove that Discord already took every open form.  A form's id is its
    own for good: found again after a gap it is dated anew (`since`), and still the same one."""
    ids = _confirmed_ids(fact, seen)
    forms = fact.get("forms") or ()
    form = next((f for f in forms if isinstance(f, dict) and f.get("id") in ids), None)
    if form is None:
        return None
    since = when if (at := _stamp(form.get("at"))) is None else at
    identity = {"question_ids": ids, "form_since": since}
    if ids == _question_ids(fact):
        identity["current_form"] = ids
    return " ".join(str(form.get("text") or "").split()), since, identity


def _single_question(fact, when):
    ids = fact.get("question_ids")
    if isinstance(ids, list) and len(ids) == 1 and isinstance(ids[0], str) and ids[0]:
        sole = fact.get("sole_question")
        extra = ({"sole_question": sole} if isinstance(sole, list) and len(sole) == 3
                 and all(isinstance(part, str) and part for part in sole) else {})
        return {"current_question": [ids[0], when], **extra}
    return {}


def _current_question(name, harness, found, asked):
    """Card identity, and text for forms, of a visible current hook question confirmed by one fresh
    `seat_fact` read; None where every form the look saw has closed since, `unconfirmed` where
    that read no longer finds the SQLite question the look saw."""
    decision, hooked_at = found.get("hooked_event"), _stamp(found.get("hooked_at"))
    if not decision or found.get("rule") != decision or hooked_at is None or decision not in marked_events(harness, "current"):
        return {}
    try:
        fact = seat_fact(name, harness)
        hooked, event, text, when = hook_state(harness, fact)
    except config.Error:
        return {}
    asking, forms = hooked == "asking" and event == decision, isinstance(fact.get("forms"), list)
    # The look's text describes only the first form it saw, which may have closed since; a
    # launch no longer publishing forms keeps the look's word for a question SQLite still holds.
    if (seen := _question_ids(found.get("form_ids"))) and (forms or not asking):
        form = _open_form(fact, seen, when) if asking else None
        return form and {"reason": form[0], **form[2]}
    if found.get("form_ids") is not None:
        return {}
    if not asking or forms or (text, when) != (asked, hooked_at):
        # Closed or replaced since, or hidden by a read that failed: only a look tells which, so
        # the look's word and its minute stand, but no card goes out on it (`needs_transition`).
        return {"unconfirmed": True}
    return _single_question(fact, when)


def _hidden_question(name, harness, found):
    """(text, since, identity) for a listed question `classify` saw in another view, while `seat_fact` confirms it."""
    seen = _question_ids(found.get("hidden_questions"))
    if not seen or found.get("hooked") != "working":
        return None
    try:
        fact = seat_fact(name, harness)
        hooked, event, text, when = hook_state(harness, fact)
    except config.Error:
        return None
    confirmed = _confirmed_ids(fact, seen)
    if not (confirmed and hooked == "asking" and event == found.get("hooked_event")
            and event in marked_events(harness, "current")):
        return None
    if isinstance(fact.get("forms"), list):
        return _open_form(fact, confirmed, when)
    return ((" ".join(str(text or "").split()), when, _single_question(fact, when))
            if _question_ids(fact)[0] in confirmed else None)


def _left_open(name, harness, found):
    """(text, since, identity) of the forms `classify` saw in tabs that seat left, while `seat_fact` lists one."""
    seen = _question_ids(found.get("hidden_questions"))
    try:
        return _open_form(seat_fact(name, harness).get("aside") or {}, seen, 0) if seen else None
    except config.Error:
        return None


def _pane_frame(pane, server):
    """(height, captured) for `pane` on `server` in one tmux call (`pane_cursor`), or None."""
    said = ("display-message", "-p", "-t", pane, "<height #{pane_height}>")
    rc, out = orch.tmux_out(*said, ";", "capture-pane", "-p", "-e", "-J", "-t", pane,
                            ";", *said, socket=server, rows=True)
    first, *rows = out.split("\n")
    if rc or not (read := re.fullmatch(r"<height ([0-9]+)>", first)) or len(rows) < 2 or rows[-1] != first:
        return None
    height, captured = int(read[1]), "\n".join(rows[:-1])
    return (height, captured) if height > 0 and strip_sgr(captured).strip() else None


def _launch_frame(name, server):
    return _pane_frame(pane, server) if (pane := orch.launch_pane(name, server)) else None


def _look_frame(name, session):
    """`_launch_frame` for one look: captured when first asked for, and the same one from then on."""
    return functools.cache(lambda: _launch_frame(name, orch.seat_socket(session)))


def _prompt_turn(name):
    """(prompted_at, native_turn) of the current prompt latch for `name`."""
    from . import plan as plan_mod
    turn, _, data = plan_mod.prompt_latch(name)
    return turn, config.native_turn(data.get("native_turn"))


def _turn_questions(name, data=None):
    """Kept native questions owned by the current turn (native id when available, else `prompted_at`),
    not yet answered, by a reply to its card or any message the owner typed since (`notify.AGAIN`),
    nor explicitly skipped.  A goal's own next turn has the last prompt's stamp."""
    turn, native = _prompt_turn(name)
    current = native if native is not None else turn
    unasked = (seat_read(name) if data is None else data).get("unasked")
    kept = [q for q in questions_kept(unasked)
            if isinstance(q.get("id"), str) and q["id"] and not q.get("ended")
            and (q.get("native_turn", q.get("prompted_at")) == current or q.get("native_turn")
                 and q.get("prompted_at") == turn and (not native or q["native_turn"][0] == native[0]))]
    if kept:
        record = config.session_record(name)
        skipped = {qid for plugin in _plugins("skipped") for qid in plugin.skipped(record, unasked)}
        kept = [q for q in kept if q["id"] not in skipped]
    if not kept:
        return []
    try:
        messages = notify.owner_messages(name)
    except config.Error:
        messages = ()
    answers = [(m["at"], m.get("replies")) for m in messages if _stamp(m.get("at")) is not None]
    return [q for q in kept if not any(q.get("at", at) < at and (ids is None or q["id"] in ids)
                                       for at, ids in answers)]


def _queue_cards(name, harness, pane, previous, pending, drawn, frame):
    """{id: whether its card still waits} of the questions looks saw in the queue or held hidden, for a
    side chat hides which left it: one is gone, as a skip no receipt names leaves it, once the seat's
    own chat, tall enough for the queue, draws its composer and no queue.  While its server has a side
    chat loaded, a pane without that chat's tabs may be it all the same: as its window narrows they
    are cut off, for up to three seconds (0.180.0)."""
    limit = screen(harness)["queue_rows"]
    if limit is None:       # moved off the harness whose queue it was
        return None
    cards = previous.get("queue_cards") or {}
    if drawn:
        gone = [qid for qid in pending if cards.get(qid) is False]
        back = drawn > len(pending) - len(gone)     # more drawn than were left: a gone one is back
        return {qid: back or qid not in gone for qid in pending}
    hidden = _question_ids(previous.get("clipped_questions")) + AskOrigins.reading(name, previous)[1]
    cards = dict.fromkeys(hidden, True) | cards
    waits = {qid for qid, waiting in cards.items() if waiting}
    if (waits and not side_chat(harness, pane) and waits.intersection(q["id"] for q in _turn_questions(name))
            and (launch := frame()) and launch[0] >= limit
            and not side_chat(harness, launch[1]) and composer_draft(harness, launch[1]) is not None
            and screen_state(harness, launch[1])[1] != notify.QUEUED_RULE
            and not orch.harness_plugin(harness).side_chat_open(
                config.session_record(name) or {}, time.monotonic() + MAIN_ACTIVITY_WAIT)):
        cards = dict.fromkeys(cards, False)
    return cards or None


def _clipped_queue(name, harness, pane, found, previous, frame, *, retire=False):
    """Live same-turn ids of a confirmed queue hidden while the launch pane is clipped, read off
    `frame`, which captures it once a look (`_look_frame`).  With a side chat in the pane, whichever
    of the two a queue drawn there belongs to, all of the seat's own live ones not gone (`_queue_cards`)."""
    limit = screen(harness)["queue_rows"]
    if limit is None:
        return []
    beside = side_chat(harness, pane)
    held = _question_ids(previous.get("clipped_questions"))
    prev = held or _question_ids(previous.get("queued_questions"))
    group = _question_ids(previous.get("queued_group"))
    candidates = []
    if (not beside and (prev or group) and found.get("state") != "asking"
            and found.get("hooked") == "working" and not found.get("interrupted")):
        live = {q["id"] for q in _turn_questions(name)}
        candidates = [qid for qid in prev or group if qid in live]
    check = candidates and pane.strip()
    origins, active = AskOrigins.reading(name, seat_read(name)) if retire else (None, ())
    if check or active:
        frame = frame()
        if active and frame and frame[0] >= limit:
            origins.retire(active)
    if beside:
        cards = previous.get("queue_cards") or {}
        return [q["id"] for q in _turn_questions(name) if cards.get(q["id"], True)]
    if not check:
        return candidates if held else []
    if not prev:
        # Only while clipped with no visible queue controls, once replies or explicit skips
        # leave as many of the confirmed ids as were drawn. A count alone never says which went.
        live = {q["id"] for q in _turn_questions(name)}
        try:
            hidden = frame and frame[0] < limit and screen_state(harness, frame[1])[:2] != ("asking", notify.QUEUED_RULE)
        except config.Error:
            hidden = False
        exact = hidden and live <= set(group) and len(live) == previous["queued_group"]["drawn"]
        return [qid for qid in group if qid in live] if exact else []
    if frame is None or frame[0] < limit:
        return candidates if frame is not None or held else []
    try:
        return candidates if screen_state(harness, frame[1])[:2] == ("asking", notify.QUEUED_RULE) else []
    except config.Error:
        return candidates if held else []


def _clipped_question(name, harness, found, record):
    """(ids, reason) for a clipped confirmed queue, or questions first asked on a launch too short
    to draw them (`AskOrigins`), still live on this same working turn."""
    held = list(dict.fromkeys([*_question_ids(found.get("clipped_questions")),
                               *AskOrigins.reading(name, record)[1]]))
    if (not held or found.get("state") == "asking"      # no hook reports a goal's own next turn
            or "working" not in (found.get("hooked"), found.get("state")) or found.get("interrupted")):
        return None
    try:
        hooked, event, _text, when = hook_state(harness, seat_fact(name, harness))
    except config.Error:
        return None
    if hooked != "working" and (event, when) != (found.get("hooked_event") or "", found.get("hooked_at")):
        return None
    by_id = {q["id"]: q["text"] for q in _turn_questions(name, record)}
    live = [qid for qid in held if qid in by_id]
    return (live, " ".join(notify.ALSO.join(by_id[qid] for qid in live).split())) if live else None


def classify(harness, pane, fact, opened_at, previous, now, interrupted=None, main=None):
    """What that live seat is doing, since when, and what decided it.  A pure function.

    The hook decides the states its manifest reserves for it, except where a rule positively
    names a different one or has an `answer`.

    A harness reports a question going up and nothing when it comes
    down, and a question is asked inside a turn that only its Stop ends: a record still holding
    the question has had no Stop since.  So where its hooks own `working`, a rule reading
    anything but a question -- the composer, a draft, a turn running -- means the question was
    answered and the turn that asked it runs on, however the screen draws it.  With neither a
    hook fact nor a rule the answer is `at_prompt`: `working` needs a `UserPromptSubmit` hook
    fact, an answered question or a rule that names it.  These are the facts, not the word a
    screen says: what the user reads is one of `session_state`'s three, and this is one of the
    things it reads.  `interrupted` is when the harness recorded the owner interrupting the
    turn, which then ended with no Stop: it ends a turn its hook began before it.
    `main` is what its harness's server says (`_main_state`), in place of the screen.
    """
    authority = config.manifest(harness).get("authority") or {}
    opened = (opened_at if isinstance(opened_at, (int, float))
              and not isinstance(opened_at, bool) else None)
    hooked, event, spoken, when = hook_state(harness, fact)
    matched, line = (None, "its own chat, beside or behind a side chat") if main else screen_rule(harness, pane)
    seen, rule = (matched["state"], matched["id"]) if matched else (main, "main")
    answerable = bool(matched and matched["answer"])
    hidden_questions = []
    # A current card is still open. Only positive evidence of another view hides it.
    if hooked == "asking" and event in marked_events(harness, "current") and not answerable:
        hidden = screen(harness)["card_hidden"]
        rows = "\n".join(_plain_lines(pane_tail(pane)))
        was_hidden = (previous.get("hooked_event") == event and previous.get("hooked_at") == when
                      and previous.get("hooked") == "working")
        if (not rows and was_hidden) or (seen != "working" and hidden and hidden.search(rows)):
            hooked, spoken, hidden_questions = "working", "its question is open in another view", _question_ids(fact)
        else:
            seen = None
    elif hooked == "asking" and seen not in (None, "asking") and authority.get("working") == "hooks":
        hooked, spoken = "working", "its question was answered; the turn that asked it runs on"
    # Esc ends a turn with no Stop, a question's turn too: the dialog goes with it.
    stopped = hooked in ("working", "asking") and interrupted is not None and interrupted >= when
    if stopped:
        hooked, spoken, hidden_questions = "at_prompt", "the owner interrupted its turn", []
    hidden_questions = [*hidden_questions, *_question_ids((fact or {}).get("aside"))]     # no word of this tab ends those
    # A screen rule with an `answer` is a menu ak puts away itself (`dismiss`), whatever the
    # seat's hook fact still says; its wait (`TICK_HUNG`) begins when that rule is first read,
    # never from an earlier question or the seat's opening.  The owner, 19 Nov 2026: "seems like
    # a bug in ak, where this shows needs you even through its just asking what I want to do.
    # Should always pick stop and wait for limit to reset"; of every harness, 26 Nov 2026: "All
    # should work the same way with ak."
    if not answerable and hooked and authority.get(hooked) == "hooks" and seen in (None, hooked):
        state, source, why, evidence, began = hooked, "hook", event, spoken, when
    elif seen:
        state, source, why, evidence, began = seen, "screen", rule, line, None
    else:
        # nothing said anything: never `working` without evidence. `began` stays
        # unknown, so the row ages from the seat's start and an unchanged seat is
        # not rewritten on every draw.
        state, source, why, evidence, began = "at_prompt", "", "none", \
            "no hook fact and no screen rule matched", None
    rule_key = _rule_key(harness, matched) if matched and source == "screen" else None
    if source and began is None:
        same = (previous.get("state") == state
                and (not answerable or (rule_key is not None
                                        and previous.get("authority") == "screen"
                                        and previous.get("rule_key") == rule_key)))
        kept = previous.get("began") if same else None
        if isinstance(kept, (int, float)) and not isinstance(kept, bool):
            began = kept
        elif (not answerable and previous.get("state") is None
              and opened is not None and opened <= now):
            # first sight of this seat: it has been in this state at least since it was last
            # opened, because nothing here watched what came before, and a seat the user has
            # opened and not been told anything about is not one that is waiting for them
            began = opened
        else:
            began = now
    return {"state": state, "since": began, "began": began,   # None where nothing knows when
            "authority": source, "rule": why, "rule_key": rule_key, "evidence": evidence,
            "answerable": answerable, "hidden_questions": hidden_questions,
            "form_ids": _question_ids(fact) if hooked == "asking" and isinstance(fact.get("forms"), list) else None,
            # what the hook alone said, kept even where a rule positively overrode it:
            # `session_state` reads it for the one thing the manifest reserves to hooks,
            # and which event said it, so a Stop on background work is not a turn in flight
            # for his own unsent text
            "hooked": hooked, "hooked_at": when, "hooked_event": event if hooked else None,
            "screen_working": seen == "working",
            # the owner stopped its last turn, as recorded or by a hook event its manifest marks
            # `interrupt`: until their next prompt the seat rests
            "interrupted": stopped or event in marked_events(harness, "interrupt")}


def seat_read(name):
    """The seat's persisted live state, or {} where it has none yet, read whole each time: never a
    parse its stat vouches for (`parsed`), as a look writes it twice and two replaces in one tick
    of the filesystem's clock can leave its stat as it was, whatever the clocks say after."""
    try:
        path = config.seat_file_str("seat", name)
    except config.Error:
        return {}
    got = config.read_regular_stat(path)
    if got is None:
        return {}
    try:
        data = json.loads(got[1].decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def seat_lock(name, wait=True):
    """Serialize the classifier's write against the one an interactive open makes."""
    return config.seat_file_lock(config.seat_state_path(name).with_suffix(".lock"), wait)


def announcing(name):
    """One look, decision and publication of that seat at a time, whoever makes it.

    A menu, the tick, `ak orch` and the seat's own hook each finish before the next begins, so
    the last to publish is the last to have looked, and an older answer can never land on the
    bar after a newer one has been written to the record.
    """
    return config.seat_file_lock(config.seat_state_path(name).with_suffix(".announce"))


def seat_write(name, **fields):
    """Merge fields into that seat's live-state record; a renamed seat is written under its name."""
    return seat_change(name, **fields)[1]


def seat_change(name, **fields):
    """The record before and after the same locked write."""
    try:
        with seat_lock(name):
            before = seat_read(name)
            return before, _seat_put(name, before, fields)
    except (OSError, config.Error) as exc:
        if not terminal_mod.taken():
            print(f"WARN could not record what {name} is doing: {exc}", file=sys.stderr)
        return {}, {}


def _seat_put(name, data, fields):
    """The write under `seat_lock`: merge fields into the record as it was just read."""
    if all(data.get(key) == value for key, value in fields.items()):
        return data
    data = {**data, **fields, "session": name}
    path = config.seat_state_path(name)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data) + "\n")
    tmp.replace(path)
    return data


def _mark_stood(name, found, sent):
    """Record that a pass's key left this reading standing (`stood = [rule_key, began]`)."""
    key, began = found.get("rule_key"), _stamp(found.get("began"))
    if sent and found.get("authority") == "screen" and key in sent and began is not None:
        seat_write(name, stood=[key, began])


def same_wait(wait, other):
    """Whether those are one wait: the target and the moment `ak wait` named it, so a seat's
    newer `ak wait` is a new wait, on the same target too."""
    return isinstance(wait, dict) and isinstance(other, dict) and all(
        wait.get(key) == other.get(key) for key in ("on", "at"))


def wait_mark(name, wait, *, expected_typed=None, **marks):
    """Put marks on that seat's wait, only while it is still that wait; True where it was.

    The tick's one write about a wait: `typed` for a line in the composer or offered directly,
    `told` once confirmed. A wait the seat replaced meanwhile -- a newer `ak wait` is a
    new wait, and `ak notify` ends one -- is left as the seat wrote it, so the compare and the
    write are one stretch under the seat's lock.

    A new direct mark (`job._direct`) is the permission to offer the line, asked under the
    caller's `notify.session_lock`: given once, on a completed wait, while no dialog of the
    harness may be open.  A question the seat asked with `ak notify` holds nothing back, as at a
    prompt typed into: it stands until its owner answers it.  It waits for no lock, so a busy
    seat is tried again and holds up no other.  Once given, only a caller naming that mark as
    `expected_typed` replaces it or takes it back.
    """
    from . import job as jobs
    offer = jobs._direct(marks.get("typed"))
    try:
        with seat_lock(name, wait=not offer) as locked, ExitStack() as held:
            if not locked:
                return False
            data = seat_read(name)
            current = data.get("wait")
            if not same_wait(current, wait):
                return False
            typed = current.get("typed")
            if (expected_typed is not None or "typed" in marks and jobs._direct(typed)) and (
                    current.get("told") or typed != expected_typed):
                return False
            if offer:
                if (not current.get("over") or current.get("told") is not None
                        or typed != expected_typed or data.get("closed_by_owner")
                        or data.get("unasked")):
                    return False
                # held through the write: a question its hook hears meanwhile comes after it
                held.enter_context(config._record_lock(config.hook_facts_path(name), wait=False))
                if hook_may_ask(name, marks["typed"].get("harness")):
                    return False
            _seat_put(name, data, {"wait": dict(current, **marks)})
            return True
    except config.RecordBusy:
        return False
    except (OSError, config.Error) as exc:
        print(f"WARN could not record what {name} is doing: {exc}", file=sys.stderr)
        return False


def replace_midturn(name, mark, new=None):
    """Replace that `continue_turns` mark -- take it off, or count a try -- only while it is
    still that mark: one saved while the Enter was confirmed -- a model switch's handover -- is
    a newer line's, so the compare and the write are one stretch under the seat's lock."""
    try:
        with seat_lock(name):
            data = seat_read(name)
            if data.get("midturn") == mark:
                _seat_put(name, data, {"midturn": new})
    except (OSError, config.Error) as exc:
        print(f"WARN could not record what {name} is doing: {exc}", file=sys.stderr)


def screen_question(harness, session, found):
    """A question decided on that seat's screen, as `notify._confirmed_question_ids` confirms
    it: by its rule, read afresh off the seat's launch pane."""
    return {"question_source": "screen", "question_rule": found.get("rule"),
            "question_harness": harness, "question_seat": session,
            "question_ids": _question_ids(found.get("queued_questions"))}


def live_state(session, harness=None, pane=None, cfg=None, now=None, *, saw=None):
    """Classify one live seat, persist what it is doing, and say what decided it.

    One capture per live seat, which is what a tick already does, on every menu draw,
    `ak orch list` and watch tick -- never on a seat whose process is gone, which has no
    screen to read.  These are the facts `session_state` reads, not a word any screen says.
    Nothing is typed and nothing is acknowledged.
    """
    name = session["name"]
    previous = seat_read(name)
    if harness is None:
        harness = seat_model(cfg if cfg is not None else config.load(), name)[0]
    if pane is None:
        pane = pane_text(session)
    at = time.time() if now is None else now
    try:
        found = observed(name, harness, pane, previous, at, saw=saw)
    except config.Error as exc:
        # a manifest somebody is in the middle of writing is not a reason for a blank menu
        if not terminal_mod.taken():
            print(f"WARN cannot read what {name} is doing: {exc}", file=sys.stderr)
        return {"state": "at_prompt", "since": None, "began": None, "hooked": None,
                "hooked_at": None, "hooked_event": None, "authority": "", "rule": "none",
                "rule_key": None, "evidence": str(exc)[:160], "answerable": False}

    origins, active = None, ()

    def snapshot(record):
        nonlocal origins, active
        origins, active = AskOrigins.reading(name, record)

    # The group its launch pane confirms now, kept beside the evidence as what this look saw:
    # replies and turns since are for whoever reads it to check against what is pending.
    question = screen_question(harness, session, found) if found["authority"] == "screen" else {}
    found["queued_questions"], pending, drawn = notify._launch_queue(name, question, before_capture=snapshot)
    if active and (retired := set(active).intersection(found["queued_questions"])):
        origins.retire(retired)
    # Fewer drawn than pending: keep that count for `_clipped_queue` to restore once replies
    # or explicit skips leave that many, only while the very ids the last look confirmed or
    # kept stand, drawn no more.  An id more or less, or one more drawn, leaves which were drawn
    # unknown.  Past a skip the look confirms those left alone, so the kept count goes first.
    confirmed = _question_ids(previous.get("queued_questions"))
    prior = previous.get("queued_group") or {"question_ids": confirmed, "drawn": len(confirmed)}
    found["queued_group"] = ({"question_ids": pending, "drawn": drawn} if drawn < len(pending)
                             and set(pending) == set(_question_ids(prior)) and drawn <= prior["drawn"] else None)
    frame = _look_frame(name, session)      # first for the ids to retire, which are read before it
    found["clipped_questions"] = _clipped_queue(name, harness, pane, found, previous, frame, retire=True)
    found["queue_cards"] = _queue_cards(name, harness, pane, previous, pending, drawn, frame)
    # A blank capture is kept only where a hook decided it: it says nothing of the screen, and
    # kept as a screen nothing reads it would put a turn in flight from nothing (`cut_off`) in
    # place of the last one read -- a turn running, or the prompt an Esc left.
    kept = pane.strip() or found["authority"]
    fields = dict(found, **stop_marks(harness, pane, found, previous, at)) if kept else {}
    if any(previous.get(key) != value for key, value in fields.items()):
        seat_write(name, **fields)
    return found


def _main_state(name, harness, record=None):
    """What its harness's server says the seat's verified main conversation does, in one short budget, or None."""
    plugin = harness_load(harness)
    if not (hasattr(plugin.module, "result_thread") and hasattr(plugin.module, "read_thread_status")):
        return None
    deadline = time.monotonic() + MAIN_ACTIVITY_WAIT
    seat = record if isinstance(record, dict) else config.session_record(name)
    if not isinstance(seat, dict) or time.monotonic() >= deadline:
        return None
    expected = plugin.queues_on(seat)
    if not isinstance(expected, str) or not expected or time.monotonic() >= deadline:
        return None
    activity = plugin.main_activity(name, expected, deadline=deadline)
    return None if time.monotonic() >= deadline else {"idle": "at_prompt", "active": "working"}.get(activity, activity)


def observed(name, harness, pane, previous, at, *, saw=None, record=None):
    """`classify` of that pane with the seat's hook facts and an interruption its harness
    recorded, on `record` where given (`interrupted_at`), and the stall the tick would type it
    back past (`stall`), writing nothing."""
    fact = seat_fact(name, harness, record)
    # only a turn its hooks say runs, or asked in, can have ended unreported; and a prompt
    # whose hook lands while the record is read is a newer turn, which the record may not
    # show yet
    ended = None
    if hook_state(harness, fact)[0] in ("working", "asking"):
        ended = interrupted_at(harness, name, record)
        if ended is None and cancelled(harness, name, pane, record):
            # seen now, and never before the turn it ends
            ended = max(at, _stamp(fact.get("at")) or at)
    if ended is not None and seat_fact(name, harness, record) != fact:
        ended = None
    facts = fact, previous.get("opened_at"), previous, at, ended
    found = drawn = classify(harness, pane, *facts)
    # What a pane that draws a side chat shows, or a busy row after its Stop, need not be the seat's:
    # its server says, or beside a side chat the hooks.  Such a pane takes no key (`off_composer`), so
    # no turn or text in it holds a line for the seat; text typed in either chat still shows (`unsent`).
    side, busy = side_chat(harness, pane), drawn["authority"] == "screen" and drawn["state"] in ("working", "asking")
    stopped = busy and drawn["state"] == "working" and str(drawn["hooked_event"]).partition("/")[0] == "Stop"
    main = _main_state(name, harness, record) if side or stopped else None
    if (side or stopped) and hook_state(harness, seat_fact(name, harness, record))[:2] != hook_state(harness, fact)[:2]:
        return observed(name, harness, pane, previous, at, saw=saw, record=record)      # its hooks say another by now
    if side or stopped and main == "at_prompt":
        found = {**classify(harness, "", *facts, main), "screen_working": drawn["screen_working"]}
    found["side"], found["screen_busy"] = side, busy and not side and found["state"] == "at_prompt"
    found["side_draft"] = drawn["evidence"] if side and drawn["state"] == "draft" else None
    # read off this same capture, so a turn since answers it as soon as the screen does; a
    # capture that failed says nothing of it.  So are its harness's login words (`login`),
    # which `stall_mark` leaves to the tick.
    blank = not pane.strip()
    at_prompt = found["state"] == "at_prompt" and not found.get("screen_busy")
    said = (recorded_error(harness, name)
            if saw is not None and (orch.harness_plugin(harness).keeps_errors
                                    or at_prompt and (not blank or found["authority"])) else ...)
    found["stall"] = (previous.get("stall") if blank else
                      stall_mark(harness, pane, name, lambda _: None, recorded=said) if at_prompt else None)
    found["login"] = (previous.get("login") if blank else
                      auth_expired_on(harness, pane_tail(pane), name)
                      if at_prompt or found["authority"] == "screen" and login_chooser(harness, pane) else None)
    if saw is not None:
        saw(harness, found, pane, said)
    held = screen_holds(harness, pane_tail(pane))
    if held is not None:    # unread work is no evidence that none runs: the last read stands
        found["holds"] = held
    return found


def screen_holds(harness, tail):
    """The background work that screen shows running, one name in Claude's terms (`held_work`)
    for each row of the `[screen] held` group of that name, or None where it cannot tell: a
    harness whose manifest reads none, or a screen not drawn as that pattern reads it -- too
    narrow for it, or a dialog over it."""
    held = screen(harness)["held"]
    found = held and held.search("\n".join(_plain_lines(tail)))
    if not found:
        return None
    return [kind for kind, rows in found.groupdict().items() if rows
            for _ in rows.splitlines()]


def holding(cfg, name, fact, harness=None, record=None):
    """The background work that seat holds: what its harness's last Stop listed (`fact`, its
    hook record), or, for a harness that runs no hooks, what its screen last showed running
    (`screen_holds`) -- unless its harness, asked now, says what still runs: work whose end
    starts no turn outlives the Stop that listed it.  A seat that held nothing is not asked.
    `harness` and `record`, where given, are the ones it runs on, else its record's now."""
    work = held_work(fact) or held_work(seat_read(name))
    harness = harness or seat_model(cfg, name)[0]
    record = record or config.session_records().get(name)
    if not (work and harness and record):
        return work
    now = orch.harness_plugin(harness).holds(record)
    return work if now is None else now


def word_from(found, asks=None):
    """What of an observation a seat's word is decided from and kept beside it: its state and
    rule, and the words its reason stands on, a question's, a draft's or the error a retry is
    typed past, its login words among them, and the questions a short launch still hides
    (`_first_asks`) -- never a spinner's own line, which a harness redraws with its timer."""
    said = (found.get("evidence") if found.get("state") in ("asking", "draft")
            else found.get("stall") or found.get("login") or found.get("side_draft")) or ""
    hidden = _question_ids(found.get("hidden_questions"))
    clipped = _question_ids(found.get("clipped_questions"))
    return [found.get("state"), found.get("rule"), said, *([hidden] if hidden else ()),
            *([{"clipped": clipped}] if clipped else ()), *([{"first": asks}] if asks else ()),
            *([{"screen_working": True}] if found.get("screen_working") and found.get("authority") == "hook" else ())]


def _first_asks(name, record):
    """[native turn, ids] still asked of those first kept while the launch was too short to draw
    them (`AskOrigins`): asked behind a screen that does not change, only this reading tells
    `unseen` of them."""
    origins, active = AskOrigins.reading(name, record)
    live = {q["id"] for q in _turn_questions(name, record)} if active else ()
    return [origins.native, ids] if (ids := [qid for qid in active if qid in live]) else None


def _turn_in_flight(harness, found):
    """Is a harness turn running now, and since when.

    A harness whose manifest reserves `working` to its hooks is the authority on its own
    turns: a `UserPromptSubmit` fact with no later `Stop` is a turn in flight even while the
    TUI still draws the composer it drew when the last one ended, which is why the row can
    no longer be talked out of it by a prompt rule.  A harness that keeps `working` on the
    screen instead says so by its at-prompt rule not matching -- a rule that named `working`,
    or no rule at all, since a screen nothing here can read is not a seat at its prompt.  A
    Stop on background work its manifest marks is a wait whose end starts the next turn, on
    either: its composer is drawn open meanwhile.
    """
    try:
        authority = config.manifest(harness).get("authority") or {}
    except config.Error:
        authority = {}
    if found.get("hooked") == "working" and (
            authority.get("working") == "hooks"
            or found.get("hooked_event") in marked_events(harness, "background")):
        return True, found.get("hooked_at")
    if found.get("state") == "working":
        return True, found.get("began")
    if (authority.get("working") == "screen" and found.get("state") == "at_prompt"
            and found.get("rule") == "none"):
        return True, found.get("began")
    return False, None


def _background_wait(harness, found):
    """Is that seat resting on a Stop marked `background`, not in a new turn the screen sees?"""
    return (found.get("hooked_event") in marked_events(harness, "background")
            and not (found.get("screen_working")
                     or found.get("authority") == "screen" and found.get("state") == "working"))


def _composer_open(harness, found):
    """Is that seat's turn over with its composer open: no turn in flight, or a Stop on
    background work whose screen does not show a new turn."""
    return not _turn_in_flight(harness, found)[0] or _background_wait(harness, found)


def questions_kept(unasked):
    """The questions a seat's record keeps back for their turn's end, in the order kept, each
    with when the seat said it (`at`) and that end (`ended`) once each is on record.  One the
    older install kept is one.  One kept since it was reopened told to ask again says when."""
    if not isinstance(unasked, dict):
        return []
    listed = unasked.get("questions")
    if not isinstance(listed, list):
        listed = [unasked]
    return [{"text": q["text"], "id": q.get("id"),
             **{key: q[key] for key in ("at", "ended", "asked_again", "prompted_at")
                if _stamp(q.get(key)) is not None},
             **({"native_turn": native}
                if (native := config.native_turn(q.get("native_turn"))) is not None else {})}
            for q in listed if isinstance(q, dict) and isinstance(q.get("text"), str)]


def _kept(questions):
    """What a seat's record keeps back: those questions, and the line reading them all."""
    return {"text": notify.ALSO.join(q["text"] for q in questions),
            "questions": questions} if questions else None


def ask_origin(harness, native):
    """Sample the launch before the hook keeps any questions or takes a seat lock."""
    try:
        if not native or not (name := config.current_session()):
            return None
        if _prompt_turn(name)[1] != native:     # a goal's own turn
            return native, False
    except (OSError, config.Error):
        return None
    try:
        limit = screen(harness)["queue_rows"]
        # seat_env explicitly names the default server with an empty string.
        server = os.environ.get(orch.SOCKET_ENV, orch.home_socket())
        frame = _launch_frame(name, server)
        return native, limit is not None and frame is not None and frame[0] < limit
    except (OSError, ValueError, config.Error):
        return native, False


class AskOrigins:
    """First observations for one native turn. Bind the turn so a later retirement
    cannot clear a new turn's questions, even if it reuses the same ids."""

    def __init__(self, name, native=None):
        self.name = name
        self.native = native if native is not None else _prompt_turn(name)[1]

    def _ids(self, data):
        origin = data.get("ask_origin")
        if not self.native or not isinstance(origin, dict) or origin.get("native_turn") != self.native:
            return {}
        ids = origin.get("ids")
        return ids if isinstance(ids, dict) else {}

    def _field(self, ids):
        return {"ask_origin": {"native_turn": self.native, "ids": ids}}

    def observe(self, data, kept, questions, clipped):
        """The field for the same write that keeps these questions."""
        ids = self._ids(data).copy()
        # A keep predating tracking already had its first appearance.
        for q in kept:
            if isinstance(q["id"], str) and q["id"]:
                ids.setdefault(q["id"], False)
        for _, question_id in questions:
            ids.setdefault(question_id, clipped)
        return self._field(ids)

    @classmethod
    def reading(cls, name, data):
        """Only ids already active before this tmux request can retire on its result."""
        origin = data.get("ask_origin")
        if isinstance(origin, dict) and (native := config.native_turn(origin.get("native_turn"))):
            origins = cls(name, native)
            active = origins.active(data)
            if active and _prompt_turn(name)[1] == native:
                return origins, active
        return None, []

    def active(self, data=None):
        """Ids first kept while the launch was too short to draw the queue."""
        ids = self._ids(seat_read(self.name) if data is None else data)
        return [qid for qid, active in ids.items() if active is True]

    def retire(self, question_ids):
        """Retired ids stay known even after their answers remove them from unasked."""
        with suppress(OSError, config.Error), seat_lock(self.name):
            data = seat_read(self.name)
            ids = self._ids(data)
            retired = {qid: None for qid in question_ids if ids.get(qid) is True}
            if retired:
                _seat_put(self.name, data, self._field(ids | retired))


def keep(name, text, question_id=None):
    return keep_questions(name, [(text, question_id)])


def keep_questions(name, questions, ask_origin=None):
    """Keep all (text, id) pairs in one write. A hook that blocks the call must leave
    none of its questions for the turn's end. A successful write ends `ak wait`."""
    try:
        with seat_lock(name):
            data = seat_read(name)
            turn, native = _prompt_turn(name)
            kept = questions_kept(data.get("unasked"))
            fields = {"wait": None}
            if ask_origin and native == ask_origin[0]:
                origins = AskOrigins(name, native)
                fields.update(origins.observe(data, kept, questions, ask_origin[1]))
            native = ask_origin[0] if ask_origin else native
            kept.extend({"text": text, "at": time.time(), "id": question_id,
                         "asked_again": data.get("asked_again"), "prompted_at": turn,
                         **({"native_turn": native} if native is not None else {})}
                        for text, question_id in questions)
            _seat_put(name, data, {**fields, "unasked": _kept(kept)})
    except (OSError, config.Error) as exc:
        print(f"WARN could not record what {name} is doing: {exc}", file=sys.stderr)
        return False
    return True


def turn_ended(name):
    """Write down that the turn that seat asked in has ended, on each question it kept back in
    that turn: by its stop hook as the stop stands, or by a look that finds it over.  The
    record's own lock is all it takes, so it is on record whoever holds the notice then."""
    if not isinstance(seat_read(name).get("unasked"), dict):
        return      # nothing kept: a stop writes nothing
    try:
        with seat_lock(name):
            data = seat_read(name)
            now = time.time()
            kept = [{"ended": now, **q} for q in questions_kept(data.get("unasked"))]
            if kept:
                _seat_put(name, data, {"unasked": _kept(kept)})
    except (OSError, config.Error):
        pass


def kept_asked(name, kept):
    """Those kept questions, the first the record keeps, are a notice now: drop them, and keep
    any kept since.  Only this drops one while its notice lock is held, so they are still the
    first, unless the record was replaced meanwhile: then nothing is dropped, and what was
    asked already is asked once (`notify._said`)."""
    try:
        with seat_lock(name):
            data = seat_read(name)
            current = questions_kept(data.get("unasked"))
            if [q["text"] for q in current[:len(kept)]] == [q["text"] for q in kept]:
                _seat_put(name, data, {"unasked": _kept(current[len(kept):])})
    except (OSError, config.Error):
        pass


def answered_kept(name, replies, at):
    """A native card reply answers only its questions, including before the turn ends: its own
    card's copy, and every copy of a question whose latest card it is.  Each question it answers
    is the owner's time, asked when first kept and answered at `at`, unless the reply naming it
    also answers a question the seat's notice asks (`notify.card_answered`), whose answer
    records it.  Those one takes the place of go with it, in its wait (`notify.again`).  What it
    answered; the caller holds the notice lock."""
    with seat_lock(name):
        data = seat_read(name)
        kept = questions_kept(data.get("unasked"))

        def words(q):       # a change of case in a title or option can name a different file
            return tuple(q["text"].split())
        latest = {words(q): q.get("id") for q in kept}

        def answers(reply, q):
            return q.get("at", at) < at and any(
                notify.replied([reply], q["text"], card)
                for card in (q.get("id"), latest[words(q)]))
        answered = [q for q in kept if any(answers(reply, q) for reply in replies)]
        before = notify.again(answered)
        first = next((q for q in answered if q.get("asked_again") == before), None)
        def lead(q):        # the question whose wait that one is: one kept before, the first's
            return first if q.get("asked_again", -math.inf) < before else q
        answered = [q for q in kept if q in answered or lead(q) is first]
        if not answered:
            return []
        _seat_put(name, data, {"unasked": _kept([q for q in kept if q not in answered])})
    notice = notify.last(name)
    renewed = {notify.question_key(q["text"]): q.get("id") for q in kept}
    noticed = [reply for reply in replies if notice and notify.card_answered(
        notice, [reply], at, renewed, before if first and answers(reply, first) else -math.inf)]
    asked = {}
    for q in answered:
        key = notify.question_key(lead(q)["text"])
        if not any(answers(reply, lead(q)) for reply in noticed):
            asked[key] = min(q.get("at", at), asked.get(key, math.inf))
    for moment in asked.values():
        history.owner_time("asked", moment, session=name)
    notify.waited(name, {"asked_at": asked}, at)
    return answered


def _stop_superseded(name, harness, found):
    """True when `found` recorded a Stop superseded by a newer in-progress prompt hook."""
    stop_at, event = _stamp(found.get("hooked_at")), found.get("hooked_event")
    if (stop_at is None or not math.isfinite(stop_at)
            or not isinstance(event, str) or event.partition("/")[0] != "Stop"):
        return False
    try:
        hooked, fresh, _text, when = hook_state(harness, hook_facts(name))
    except config.Error:
        return False
    return (hooked == "working" and fresh.partition("/")[0] == "UserPromptSubmit"
            and when is not None and when > stop_at)


def ask_kept_back(name, harness, found, held=False):
    """A fresh look found that seat's turn ended: the question it kept back is asked now.

    Ended is a prompt, a draft there, or a Stop on background work -- never a dialog, which is
    a turn waiting.  Its callers have just looked: `look_at`, the health pass after its own
    look, and every typer under the seat's typing lock (`type_checked`, `held`), so no line
    ak types opens a turn on a seat that stopped on a question before that question is asked.
    `live_state` is itself read under that lock, which is the notice's own, so it asks
    nothing.  The end goes on record first (`turn_ended`): a look that finds the notice lock
    taken leaves the asking to whoever next holds it -- a typer, the owner's prompt
    (`notify.answered`) or the next look.  A Stop already superseded by a newer user prompt
    neither marks nor promotes unended questions, leaving already-ended ones eligible.
    """
    kept = seat_read(name).get("unasked") if harness and found else None
    if (not isinstance(kept, dict) or found.get("state") == "asking"
            or not _composer_open(harness, found)):
        return
    superseded = _stop_superseded(name, harness, found)
    if not superseded:
        turn_ended(name)
    try:
        with nullcontext(name) if held else notify.session_lock(name, wait=False) as current:
            if current:
                notify.ask_kept(current, ended=superseded, observed=questions_kept(kept))
    except (config.Error, OSError):
        pass


def marked_events(harness, mark):
    """Hook events the manifest marks with `mark` (a background wait, an interrupt), as
    `hook_state` names them, or ().  No names live here."""
    try:
        events = (config.manifest(harness).get("hooks") or {}).get("event") or ()
    except config.Error:
        return ()
    marked = []
    for entry in events:
        if not isinstance(entry, dict) or not entry.get(mark):
            continue
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        kinds = entry.get("kinds")
        if isinstance(kinds, list):
            marked.extend(f"{name}/{kind}" for kind in kinds if isinstance(kind, str))
        else:
            marked.append(name)
    return tuple(marked)


def look_at(session, cfg=None, pane=None, now=None, *, saw=None, held=False):
    """(harness, what its screen and hooks say) for one seat, recorded as it always was.

    The observation `session_state` decides on, kept apart from it: this captures a pane and
    writes the classifier's own record, and the decision itself does neither.  A seat nobody
    is in has no screen to read, and answers (None, {}).  A look that finds the seat's turn
    ended asks the question it kept back during it (`ask_kept_back`, `held` as there).
    """
    if any(session.get(key) for key in orch.CLOSED):
        return None, {}
    try:
        harness = seat_model(cfg if cfg is not None else config.load(), session["name"])[0]
    except config.Error:
        return None, {}
    if not harness:
        return None, {}
    try:
        found = live_state(session, harness, pane=pane, cfg=cfg, now=now, **({"saw": saw} if saw is not None else {}))
    except (config.Error, OSError):
        return harness, {}
    ask_kept_back(session["name"], harness, found, held=held)
    return harness, found


def plan_text(name):
    """The session's latest plan, or an empty string without one.

    An orchestrator renamed with `ak orch rename` still
    writes under the name it was launched with, so a plan under any name whose rename
    pointers lead here is this session's, and of several the one written last wins.
    """
    from . import plan
    try:
        return parsed.read(plan.path(name), _replaced)
    except (OSError, config.Error):
        return ""


def _replaced(path):
    return path.read_text(encoding="utf-8", errors="replace")


def plan_progress(name):
    """(done, total) from the session's latest plan, or (0, 0) without one: done as the stop
    hook reads it (`plan.is_open`), so the bar and the seat's word never disagree."""
    from . import plan
    lines = [line for line in plan_text(name).splitlines() if plan.BOX.match(line)]
    return (sum(not plan.is_open(line) for line in lines), len(lines))


def unsent(name, harness, found, session, cfg=None):
    """Typed text nobody sent at a quiet prompt once nobody is in the seat to see it, else "".
    Text in the composer never changes the word (owner, 14 Oct 2026): the seat the owner left
    reads what its runs and its turn say, and its row still marks what they never sent.  Three
    seats once read `working` over their own unsent text for nineteen hours while they believed
    each had their message.  While a client is attached it is their typing; a Stop on
    background work is a quiet prompt, its composer open, and so is a turn refused for usage,
    whose hooks never saw it end (`usage_wait`)."""
    text = found.get("evidence") if found.get("state") == "draft" else found.get("side_draft")
    if (not harness or any(session.get(key) for key in orch.CLOSED) or session.get("attached")
            or not text
            or not (seat_read(name).get("usage_wait") or _composer_open(harness, found))):
        return ""
    if own_line(name, harness, session):
        return ""
    return " ".join(str(text).split())


def session_state(name, now=None, session=None, cfg=None, records=None, number=None,
                  run_numbers=None, index=None, silent=None, live=None, harness=None,
                  previous=None, auth_out=None, gh_out=None, token_out=None, card=False,
                  stalls=None, mine=None, paused=None, for_bar=None):
    """`working`, `needs you`, `done`, `idle`, `out of usage` or `paused`, and why.  The one
    decision.

    Every screen reads this and says one of those six words: the menu row, the project
    heading, the top line, `ak orch list`, `ak orch why`, the seat's own status bar and its
    window title.  It works until it is done or it is blocked on him, or he closed it and
    it sits idle, or its usage ran out; nothing else exists.  It decides from recorded notices, runs and the
    screen, never from when the seat's turn began, and a new fact gets a field of its own
    (`stopped_at` means closed).

    Top wins, and the ladder is the whole of it:

    * a login this harness needs is expired -- only he can fix it;
    * the `gh` login a run of its own needs is expired, which is the same news about the one
      login no harness owns, and is said only on the seats whose runs cannot push without it;
    * a worker token dies within a fortnight or is dead -- every session says so, on any
      harness, because any seat's next turn on it can be the one that fails;
    * a question on its screen is him even during a turn, and so is one it asked with `ak
      notify needs` that nothing has answered, whatever turn runs and paused or not; so is a
      move to another account that failed, whatever its runs do;
    * a question it left open in another tab needs its owner where nothing else does, before any other word;
    * the owner paused it (`paused`), whatever of it still runs out;
    * a safety check refused its last turn and ak asked him to get it going (`safety_held`,
      `health`), whatever its runs and its usage do;
    * a run it launched is unfinished and resumes itself, so the seat is working;
    * a harness turn is in flight, so the seat is working (a turn past three hours says so
      in its reason and keeps the word) -- parked run or not;
    * an error it launched is parked with no scheduled resume and still needs his
      attention -- recent, unacknowledged, not handed back or superseded -- or a run
      is stalled, or a merge wait only its age turned away;
    * its subscription ran out and ak resumes it when the usage comes back, so the seat is
      out of usage until then (`resumes_at`), or working while a move to another account
      that failed is retried;
    * its turn stopped on an error the tick types it back past, as its look saw it (`stall`),
      so the seat is working, `retrying: <error>`, until the tick gives up (`stalls`); or on
      its login words still on its screen, once the tick found that login working again, until it
      typed past them;
    * a run of its own merged and its project has yet to prove itself live (`awaiting_live`),
      so the seat is working, unless a run below or a watcher's alert is his;
    * nobody is in the seat any more and its number is the way back in: one the owner closed
      rests, `idle`, and one gone on its own needs them while it owes work, else is `done`
      where its plan is finished;
    * otherwise it is at its prompt with nothing running: the owner's again where a watcher's
      alert or a question on its screen says so; `working` for an active revive (`owed_lines`),
      or `idle` while a wait, run or job result awaits delivery at a quiet prompt; then
      where something of its own is still theirs (`still_owed`: work its plan owes, a question
      kept back), a line owed being working until the tick has sent it back (`goes_back`); with
      nothing asked or owed it is `done` where its plan is finished and no run of its own sits
      undecided, else `idle`.

    An ended run is its orchestrator's business: the run hands its ending back to the seat
    that launched it, so no reason ever names a run or sends him to one -- unless the
    run is parked with no scheduled resume and still needs his attention.

    Every argument is a fact, and every one of them is read where it is left out: `session`,
    `cfg`, `records`, `mine` (this seat's own among them, `own_runs`) and `index` (a
    `transitions.supersession_index` over the same records) are one draw's, handed down so a
    screen full of seats reads each of them once; `number` is this
    seat's number on the menu, which a gone seat's reason names; `silent` is one draw's map
    of run directory name to how long that run has been quiet; `live`/`harness` are what
    `look_at` read off the seat's own screen and hooks, `auth_out` what the last tick's `auth`
    verbs answered per harness, `gh_out` what it found about `gh`, `token_out` what its daily
    worker-token ask found, and `previous` the record of
    the last word. `run_numbers` is kept for callers that still hand it down and is read no more.

    Typed text nobody sent is never a word nor a reason: once no client is attached, the answer
    carries it as `unsent`, which a row marks (`menu.seat_cells`) and opens under it
    (`menu.detail`).  Never a `card`'s: what the owner never sent is not Discord's.

    Deciding is the whole of it: nothing here captures a pane, writes a record, sets an
    option or tells anybody -- not even through a lookup, which is why the seat and its
    number are read from `orch.listing(reconcile=False)` and never from the reconciling one.
    `look_at` does the looking and `announce_state` the remembering and the publishing.
    """
    from . import menu as menu_mod    # here, not at the top: the menu imports this module
    from . import run as run_mod
    at = time.time() if now is None else now
    if session is None:
        session = next((s for s in orch.listing(reconcile=False) if s["name"] == name),
                       None) or {"name": name}
    if live is None:
        live = seat_read(name)
    if auth_out is None or gh_out is None or token_out is None or stalls is None:
        saved = look.once("watch state", load_state)    # one read a pass, so only read
        auth_out = (saved.get("auth_out") or {}) if auth_out is None else auth_out
        gh_out = (saved.get("gh_out") or {}) if gh_out is None else gh_out
        token_out = saved.get("worker_tokens") if token_out is None else token_out
        stalls = (saved.get("stalls") or {}) if stalls is None else stalls
    paused = config.paused(name) if paused is None else paused
    if harness is None and not any(session.get(key) for key in orch.CLOSED):
        try:
            harness = seat_model(cfg if cfg is not None else config.load(), name)[0]
        except config.Error:
            harness = None
    answer = _session_state(name, at, session, cfg, records, number, run_numbers, index,
                            silent, live, harness, auth_out, gh_out, token_out,
                            menu_mod, run_mod, terminal_mod, stalls, mine, card, paused, for_bar)
    needs = answer["word"] == "needs you"
    if (harness and (card or not needs) and not any(session.get(key) for key in orch.CLOSED)
            and (left := _left_open(name, harness, live))):
        text, since, form = left
        if not needs:
            answer = {"word": "needs you", "reason": text or "waiting for you", "since": since, "question": True,
                      "in_turn": answer["word"] == "working",
                      **({**form, "current_form": form["question_ids"]} if card else {})}
        answer["aside"] = form["question_ids"]
    # `since` is the beginning of this run of this word, the way the classifier carries
    # `began`: unchanged, it keeps counting from where it started; changed, it starts now,
    # because a fact older than the change is not when the word began.  Only the first
    # sight of a seat takes the rung's own evidence, having nothing better to go on.  `paused`
    # has no time beside it.
    if previous is None:
        previous = seat_read(name)
    if previous.get("word") == answer["word"]:
        restarted = token_episode_restarted(answer, token_out, previous.get("word_since"))
        answer["since"] = (restarted if restarted is not None
                           else previous.get("word_since", answer["since"]))
    elif previous.get("word") is not None and answer["word"] != "paused":
        answer["since"] = at
    draft = "" if card else unsent(name, harness, live, session, cfg)
    if draft:
        answer["unsent"] = draft
    return answer


def _lone_queue(found):
    """Single confirmed screen queue id on `found`, else []."""
    ok = (found.get("state") == "asking" and found.get("authority") == "screen"
          and found.get("rule") == notify.QUEUED_RULE)
    ids = _question_ids(found.get("queued_questions")) if ok else []
    return ids if len(ids) == 1 else []


def _open_record_seat(session):
    """If `session` is a record-only row on agentkit's own server and that exact seat is now
    open (and not owner-stopped), return its live row; else None."""
    name = session["name"]
    if (not orch.on_own_server(session) or session.get("exited")
            or not any(session.get(key) for key in orch.CLOSED)
            or seat_closed_by_owner(name)):
        return None
    live_row = orch.open_seat(name)
    if live_row is None:
        return None
    return {**live_row, **({"repo": session["repo"]} if "repo" in session else {})}


def _outside_stale_look():
    # The pass's session file, harness and watch state may predate the reopened seat.
    return look.aside()


def announce_state(session, cfg=None, look=False, **facts):
    """Decide what that seat is, write down when that word began, and publish it.

    Every screen that draws a row does this, and the watch tick does it too, so a word that
    turns over between ticks still has one beginning and not one per draw.  Only a change is
    written, the bar's too: what it last told is named on its own session (`statusbar._tell`), so
    a set that failed, a seat that was closed and a seat given the same name again all come
    right on the next screen rather than waiting for the word to change.  The bar is the row's
    own values, written through the one writer, and a changed word reaches every other seat's bar
    at once, since each counts this one; the desktop notice is the card's own, sent where the
    card is queued, never here.

    All of it happens under `announcing`, and `look` has the seat's screen and hooks read
    there too (`look_at`), so the record and the bar always carry the same word, and it is
    the one the newest facts say.  `held` says the caller holds the seat's lock, under which
    that look asks a question the seat kept back (`look_at`).  `read` reads the runs there too, so
    a run a draw before this one saw is in them; where it fails, the decision and the bar each
    read them.  `observed`, where given, receives the effective `session` and `live` dict that
    decision read, so a caller explaining the row reads that same look rather than the file.
    """
    name = session["name"]
    read = facts.pop("read", None)
    on_look = facts.pop("on_look", None)
    looked = facts.pop("looked", False)
    dismissed = facts.pop("dismissed", None)
    held = facts.pop("held", False)
    recheck = facts.pop("recheck", False)
    observed = facts.pop("observed", None)
    with announcing(name), ExitStack() as stack:
        if recheck:
            stack.enter_context(_outside_stale_look())
            if not seat_closed_by_owner(name):
                current = orch.own_seat(name)
                if current is None:
                    return    # no evidence to replace a published word or bar
                if not current["exited"]:
                    session = current
        elif (live_row := _open_record_seat(session)) is not None:
            session = live_row
            stack.enter_context(_outside_stale_look())
        if read:
            with suppress(config.Error, OSError, ValueError):
                facts["records"] = read()
        was_asking = look and seat_read(name).get("state") == "asking"
        if look:
            facts["harness"], facts["live"] = look_at(session, cfg=cfg, held=held, **({"saw": on_look} if on_look is not None else {}))
            if dismissed:
                _mark_stood(name, facts["live"], dismissed)
            follow_model(config.load() if cfg is None else cfg, name)
        previous = seat_read(name)
        if facts.get("live") is None:
            facts["live"] = previous
        # what it was decided from goes beside it, read before deciding: a classifier-only write
        # since (a typing preflight's), or an answer or skip, is a reading nobody has published yet
        # (`unseen`)
        decided = word_from(facts["live"], _first_asks(name, previous))
        answer = session_state(name, session=session, cfg=cfg, previous=previous, for_bar=facts, **facts)
        if observed is not None:
            observed.update(session=session, live=dict(facts["live"]))
        went_on = _stamp(previous.get("went_on"))
        if answer["word"] != "needs you" and not owner_question(notify.last(name)):
            # `paused` carries no `since`, and a card pass may have seen a dialog the row never did.
            # A gone seat with a run or wait reads `working` before its standing question, which still stands.
            at = time.time() if facts.get("now") is None else facts["now"]
            seen_on = _stamp(at if was_asking or answer["since"] is None and previous.get("word") != answer["word"]
                             else answer["since"])
            if seen_on is not None and seen_on > (went_on or 0):
                went_on = seen_on
        if (previous.get("word") != answer["word"] or previous.get("reason") != answer["reason"]
                or (previous.get("unsent") or "") != answer.get("unsent", "")
                or previous.get("word_since") != answer["since"]
                or previous.get("went_on") != went_on
                or previous.get("word_from") != decided
                or looked and previous.get("looked_from") != decided):
            seat_write(name, word=answer["word"], reason=answer["reason"],
                       unsent=answer.get("unsent", ""), word_since=answer["since"],
                       **({"went_on": went_on} if went_on != previous.get("went_on") else {}),
                       word_from=decided, **({"looked_from": decided} if looked else {}))
        if (look and answer["word"] == "needs you" and answer.get("question")
                and not session.get("legacy") and not any(session.get(key) for key in orch.CLOSED)
                and (ids := _lone_queue(facts["live"]))):
            notify.observe_displayed(name, ids)
        if recheck:
            stack.close()    # share the bars in the outer pass, still under announcing
            statusbar.refresh_listing()
        statusbar.redress(session, answer, records=facts.get("records"), mine=facts.get("mine"))
        if previous.get("word") != answer["word"]:
            statusbar.retell(session, news=answer["word"] == "needs you")
    return answer


# A harness may fire a failed turn's hook before it records what the turn failed on: the record
# held the hook's words 0.14 s after StopFailure began, measured twice (2.1.328, 19 Nov 2026).
# Past this many seconds without them, the hook's look settles the seat on the record as it is.
RECORD_WAIT = 5


def hook_look(launched, answered_at=None, said="", prompt=False, card=None, records=None):
    """Look at that one seat again and publish what it is: its own hook's word, at once.

    hooks/seat-state.sh starts this in the background on every event it hears -- a turn
    begun, a turn ended, a question going up -- so the seat's record and its bar move then, and
    not at the next menu draw or tick, while the harness waits on nothing.  `launched` is the
    name the harness carries.  A Stop that hands over its background work is the one
    hooks/orchestrator-stop.sh writes down once it has judged it, and that one starts this look
    then, however long the judging took.  Both hooks write that fact under the name the seat
    goes by now, which is where it is read.

    Only a hook in the seat's own pane, on the seat's own server, moves its bar: a harness under
    some other tmux, or a test's sandbox with a seat's name in its environment, never paints a
    real seat's bar with facts that are not that seat's. The owner's prompt timestamp travels
    through the same check before answering a question; waiting for its notice lock happens
    here, off the harness's path.  A prompt `said` that is a line ak typed into the seat is the
    seat's own news, never the owner's answer (`notify.ak_prompt`): the harness's hook reports
    it as it reports the owner's words.  A `prompt`, unlike an answer through the harness's
    question tool, is the owner's only where the seat's conversation says so
    (`notify.answer_written`), which every other look also asks: the owner's message reaches it
    after their prompt hook ran.  An answer on the harness's own question `card` names the
    questions it answers, and answers only those (`notify.answered`).  All it decides from is
    one read of the runs, `records`: the warm looker's, else its own.

    Each of its starts starts it unmarked, in a session of its own: it marks itself.
    """
    owner.mark("seat look")
    here, pane = os.environ.get("TMUX", "").partition(",")[0], os.environ.get("TMUX_PANE", "")
    if not here or not pane:
        return None
    name = config.resolve_session(launched)
    number, session = orch.live_seat(name, here, pane)
    if session is None:
        return None
    if answered_at is not None and card is not None:
        notify.answered(name, answered_at, replies=card["said"], asked=card["asked"])
    elif answered_at is not None and not notify.ak_prompt(name, said, notify.last(name)):
        if not prompt or notify.answer_written(name, answered_at, notify.PROMPT_WRITTEN) is None:
            notify.answered(name, answered_at)
    else:
        notify.answer_written(name)
    cfg = config.load()
    harness = seat_model(cfg, name)[0]
    from . import menu as menu_mod
    if records is None:
        try:
            records = menu_mod.run_records()
        except (config.Error, OSError, ValueError):
            pass    # unread, never no runs: each decision below reads, and fails, as alone
    # A turn its harness says failed settles its account before its word is told, as the tick
    # does: a spent subscription moves now, not at the next tick, and never reads `working`.
    # It settles on the record and pane every later look reads, waiting `RECORD_WAIT` at most for
    # the hook's words on record and the pane to leave `working`: a failed hook fired before the
    # turn's end draws makes `seat_account` hit "nor typing" under its lock, leaving the refusal
    # for a tick.  Measured on installed ak (2ddb06785), 1 Dec 2026 (real seat, two logins,
    # loopback refusing both, six logged runs): one read `working` 25 ms before the refusal drew
    # and waited 48 s for the tick (five parked within 0.1 s; one of six uninstrumented runs
    # missed the first login the same way).  The owner, 19 Nov 2026: "Obvisouly the account
    # should switch if another has usage remaining. This should happen as fast as possible."; of
    # every harness, 26 Nov 2026: "All should work the same way with ak."
    failed = marked_events(harness, "failed")
    until = time.monotonic() + RECORD_WAIT
    fact = hook_facts(name)
    settling = bool(failed and hook_state(harness, fact)[1] in failed
                    and orch.launch_pane(name, orch.seat_socket(session)) in (None, pane))
    if settling:
        settle_seat = _harness_session(session)
        words = str(fact.get("text") or "").strip()
        while (left := until - time.monotonic()) > 0:
            if not words or recorded_error(harness, name, words=True) in (None, words):
                if (left := until - time.monotonic()) <= 0:
                    break
                captured = pane_capture(settle_seat, timeout=left)
                if captured is not None and screen_state(harness, captured)[0] != "working":
                    break
            if (until - time.monotonic() <= 0 or hook_facts(name) != fact
                    or (left := until - time.monotonic()) <= 0):
                break
            time.sleep(min(0.05, left))
    if settling and hook_facts(name) == fact:
        settle_account(cfg, session, note, records)
        # A harness whose resume takes no first prompt leaves an account move's mark without
        # `launched` for the tick's `switched turns` (`continue_turns`); a look that moved it
        # would otherwise wait up to three minutes for cron's tick.  Measured on the installed ak,
        # 30 Nov 2026, a real 1.4.25 seat with two logins and a loopback server refusing the
        # first: the look parked it and moved the seat 0.25 s later; no line was typed in the
        # 60 s after, no tick having been started.  The owner, 19 Nov 2026: "Obvisouly the account
        # should switch if another has usage remaining. This should happen as fast as possible.";
        # of every harness, 26 Nov 2026: "All should work the same way with ak."  Ask for the seat
        # and start a tick so the tick stays the only process that types into a seat.
        mark = seat_read(name).get("midturn")
        if isinstance(mark, dict) and mark.get("account") and not mark.get("launched"):
            seat_pass.ask(name)
            start_tick()
    # A limit menu drawn once another event's fact replaced the failed turn's stood until the
    # tick's pass, three minutes at most, the seat `needs you` (measured 22 Nov 2026).  The owner,
    # 19 Nov: "Should always pick stop and wait for limit to reset"; asked whether ak should check
    # for it on every later event, 20 Nov: "Yes, build it".  So every look puts it away, its key
    # only at this look's own pane and only where that is the launch pane or the session names
    # none (a hook or wrapper look starts in its harness's pane, never a pane the owner merely
    # selected; asked on 26 Nov 2026 whether to drop sessions naming no launch pane, the owner:
    # "Build them").  Where the session names another pane, none (20, 24 Nov).  When it sends a
    # key it asks the tick for a pass over this seat and starts a tick (`start_tick`); the tick
    # settles it.  Settling it in this look instead, as chosen on 27 Nov 2026, was built three
    # ways and refused in nine reviews, each for a second process settling a seat beside the
    # tick; asked on 4 Dec 2026 whether to keep asking the tick (measured: a seat reopened on its
    # second login 1.4 s after the event), the owner: "Keep as built".  A manifest somebody is in
    # the middle of writing has no rule, as `live_state` reads it.
    dismissed = set()
    with suppress(config.Error):
        if (any(rule["answer"] for rule in screen(harness)["rules"])
                and orch.launch_pane(name, orch.seat_socket(session)) in (None, pane)):
            dismissed = dismiss(dict(session, pane=pane), harness)
            if dismissed:
                seat_pass.ask(name)
                start_tick()
    # A harness whose manifest marks no `failed` event ends a refused turn with no hook, so the
    # look when its screen rests would otherwise wait for the next tick (up to three minutes).
    # Measured on a 0.172.0 harness, 30 Nov 2026 (loopback server answering 429, every hook name
    # its parser knows registered): `UserPromptSubmit` and `PreModelRequest` fired before the
    # request, nothing in the 26 s after the refusal (no `Stop`, no `notify`), while its rollout
    # took `event_msg/task_complete` with its refusal error within 0.2 s; on a real 0.172.0 seat
    # with #4489 (same day, two logins with room, no tick run), the refusal drew 0.38 s after
    # the prompt and left the seat `working` with no asking for 61 s because its last hook fact
    # stayed the prompt.  The owner, 19 Nov 2026: "Obvisouly the account should switch if
    # another has usage remaining. This should happen as fast as possible."; of every harness,
    # 26 Nov 2026: "All should work the same way with ak."  Read the last turn's error from this
    # look's own observation as `seat_account` reads it: where `keeps_errors`, in whatever state
    # the look read the seat (the record says the turn ended; a prompt hook with no `Stop` after
    # it cannot say it did not); else from the screen stall only at an authoritative prompt.
    # Ask the tick for a pass on an unhandled usage refusal.
    ask_pass = False

    def check_refusal(looked_harness, found, looked_pane, said):
        nonlocal ask_pass
        if looked_harness != harness:
            return
        with suppress(config.Error):
            if (not orch.harness_plugin(looked_harness).keeps_errors
                    and (found.get("state") != "at_prompt" or not found.get("authority")
                         or found.get("screen_busy"))):
                return
            line, outcome, _ = _turn_failure(looked_harness, name, looked_pane, recorded=said)
            if outcome not in (SPENT, LIMITED):
                return
            refused = seat_read(name).get("usage_refusal")
            # A provider refuses every spent login in the same words where it names no time, so
            # the handled line holds the look back only while no prompt has gone in after its
            # `at`; the pass it asks for (`seat_account`) decides.  Measured on the installed ak,
            # 1 Dec 2026, a real 0.172.0 seat on three logins, a loopback server refusing the
            # first two in the same words: the seat moved to the second, ak typed the continue
            # line (stamped as a prompt), the second login refused it, and the look read the
            # refusal and asked nothing (a tick ran only because the harness then drew its limit
            # chooser and the look that put it away started one; without that, cron's next tick,
            # up to three minutes later).  The owner, 19 Nov 2026: "Obvisouly the account should
            # switch if another has usage remaining. This should happen as fast as possible.";
            # of every harness, 26 Nov 2026: "All should work the same way with ak."
            handled = (isinstance(refused, dict) and refused.get("line") == line
                       and refused.get("handled"))
            handled_at = _stamp(refused.get("at")) if handled else None
            ask_pass = not handled or (
                handled_at is not None and prompted_at(name) > max(handled_at, 0))

    answer = announce_state(session, cfg=cfg, look=True, number=number, records=records,
                            on_look=check_refusal if harness and not failed and not dismissed else None,
                            looked=True, dismissed=dismissed)
    if ask_pass:
        seat_pass.ask(name)
        start_tick()
    # The tick's pass for this one seat: what it is owed goes in at the event that ends its
    # turn or answers its question, not at a tick minutes later, and a move before the
    # `continue` below, which would begin its next turn on the model it is leaving.
    if seat_read(name).get("owed_lines"):
        tell_moves(name, note)
    if stop_enforced(harness):
        # A completion is already an event, not a suspected stall. The wrapper supplies
        # this look even where the harness has no native Stop callback.
        if stop_nudge(session, harness, pane_text(session), notify.last(name),
                      menu_mod.run_records() if records is None else records, False,
                      lambda _: None):
            # under the seat's lock and the name it goes by, as a rename publishes: a record
            # published under a name a rename retired meanwhile outlives the live one on a
            # rename back, taking the seat's `ak wait` with it
            with notify.session_lock(name) as held:
                answer = announce_state(dict(session, name=held), cfg=cfg, look=True,
                                        number=number, records=records, looked=True, held=True)
    return answer


def hook_meters(launched, conversation, account, rendered, *windows):
    """What a seat's status render carried of its login's limits, where it differs from its
    conversation's note: a change becomes that login's reading at the render's moment.

    The seat's status hook hands in its login ("" for the usual one), the moment the render
    began and each window as `<window> <words>`, its jq's words for the numbers.  An idle seat
    renders its last answer again and again, so the note, state/limits-<conversation>.json, holds
    each window as `[login, words, moment]`; a window it did not hold is only kept, as its numbers
    may be as old as the seat's last answer.  Only this changes the note, under an exclusive lock
    on it from read to write, so windows are judged in the order renders began, whatever order
    their hand-ins arrive in.  Written in place (a rename would take the lock's file away), in
    json.dumps's spacing, which the hook matches, and before the reading: a hand-in that dies
    between the two loses that reading, never shows numbers as newer than they are.
    """
    rendered = float(rendered)
    cfg = config.load()
    harness, provider = seat_model(cfg, config.resolve_session(launched))
    fd = os.open(config.STATE / f"limits-{conversation}.json", os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+") as note:
        fcntl.flock(note, fcntl.LOCK_EX)
        try:
            held = json.loads(note.read())
        except ValueError:
            held = {}
        changed = {}
        for window, _, words in (line.partition(" ") for line in windows):
            was = held.get(window)
            if was and was[2] >= rendered:
                continue
            if was and was[:2] != [account, words]:
                changed[window] = words
            held[window] = [account, words, rendered]
        note.seek(0)
        note.write(json.dumps(held))
        note.truncate()
        note.flush()
        if harness and changed:
            usage.record_turn_meters(cfg, provider, orch.harness_plugin(harness).status_meters(
                changed), account or None, now=rendered)


def pane_reads(form):
    """What tmux expands that format to for this pane, or None where it cannot say."""
    here, pane = os.environ.get("TMUX", "").partition(",")[0], os.environ.get("TMUX_PANE", "")
    rc, out = orch.tmux_out("-S", here, "display-message", "-p", "-t", pane, form, socket="",
                            timeout=5)
    return out if rc == 0 else None


def pane_left(pid):
    """Return once this pane no longer runs that process, as tmux has it: ended, or the pane
    given another.  At once for no process, or where tmux cannot say."""
    while pid and pane_reads("#{pane_dead} #{pane_pid}") == f"0 {pid}":
        time.sleep(0.05)


def start_look(launched, ending=False):
    """`hook_look` for that seat in a process of its own session, through `looker.py` as
    hooks/seat-state.sh asks it: whoever starts it -- the stop hook, the seat's wrapper -- ends
    none of it by ending, and may wait on it.  One `ending`, the wrapper's as it ends, waits
    until the process its pane runs now has ended too (`pane_left`), then looks: only then does
    tmux have the seat closed.  The process, or None outside a tmux pane, which is where every
    seat's harness runs, or where none could start."""
    if not (os.environ.get("TMUX") and os.environ.get("TMUX_PANE")):
        return None
    here = Path(__file__).resolve()
    argv = ([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
             "from agentkit import watch; watch.pane_left(sys.argv[3]); "
             "watch.hook_look(sys.argv[2])",
             str(here.parents[1]), launched, pane_reads("#{pane_pid}") or ""]
            if ending else ["python3", str(here.with_name("looker.py")), launched])
    try:
        return subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, env=owner.unmarked())
    except OSError:
        return None


def still_owed(name, stopped, check=True):
    """Why a seat with nothing running and nothing asked on its screen or in its notices is
    still the owner's, or None where it rests.  Work its plan owes is a stop that going back did
    not move (`goes_back`): the stop hook's own test says which (`stop.owed_line`, the done
    check a finished plan owes only where `check`), so this word and the turn's end never
    disagree -- except after
    a turn the owner `stopped`: they are in the seat and know (owner, 14 Oct 2026).  So does a
    question it kept back for its turn's end.  Any ending of its runs is typed into the seat at
    its next quiet prompt, so it is the seat's to act on, not theirs."""
    from . import stop as stop_mod    # stop imports this module
    line = None if stopped else stop_mod.owed_line(name, check)
    if line is not None or seat_read(name).get("unasked"):
        return f"stopped with work open: {line}" if line else "stopped with work open"
    return None


def goes_back(name, harness, found, session, stalls):
    """Whether the tick has yet to send that seat, owing a line at its prompt, back to it
    (`stop_nudge`): nobody but ak can move it until that has been tried on the words it shows.
    Not where the tick's own passes keep it from that rule: an account pass past a refusal
    (`usage_refusal`), a stall it holds (`stalls`).  A draft is the owner's, and a screen nothing
    reads takes no line."""
    marks, side = seat_read(name), found.get("side")
    said = marks.get("stop_said")
    if (not harness or not (side or said) or found.get("state") != "at_prompt" or not found.get("authority")
            or found.get("screen_busy")
            or marks.get("unasked") or standing(name, marks.get("usage_refusal")) or standing(name, stalls.get(name))
            or session.get("legacy")):
        return False
    return not stop_answered(harness, marks, said, side)


def _news_owed(name, mine, read=True, marks=None):
    """(word, reason, bar) for a line ak still has to type into that seat, or (None, None, None):
    a line `revive` owes it (`tell_owed`, non-switch `owed_lines`) is active recovery (`working`),
    even while no rule or hook `read` its screen (a reopened harness is still drawing its prompt).
    Once a rule or hook `read` the screen, a result queued for the next quiet prompt leaves
    the seat `idle`.  This includes the end of its `ak wait`, a job's pending hand-back and
    a run ending the seat must decide, excluding routine endings and those riding on its
    next prompt (`handback.ending_rides`).  `reason` names the wait, run or job for diagnostics
    (`ak orch why`); `bar` holds the short wording for line two of the seat's own bar, naming no
    run or job id.  A move's line (`switch`) is none of them: it tells the seat nothing, and
    waits only for a prompt that takes it (`takes_line`)."""
    marks = seat_read(name) if marks is None else marks
    if any(not owed.get("switch") for owed in marks.get("owed_lines") or ()):
        return "working", "telling it what it missed while it was gone", ""
    if not read:
        return None, None, None
    if wait := wait_unheard(marks):
        return ("idle", f"waiting to deliver end of wait on {wait.get('on')}",
                "its wait is over: it hears so once the chat is free")
    for run_dir, state in mine:
        if (handback.owes_ending(state) and not handback.routine_ending(state)
                and not handback.ending_rides(state)):
            return ("idle", f"waiting to deliver run {run_dir.name} result",
                    "a result waits until the chat is free")
    from . import job as jobs
    if job_ids := look.once("pending job handbacks", jobs.pending_handbacks).get(name):
        return ("idle", f"waiting to deliver job {job_ids[0]} result",
                "a result waits until the chat is free")
    return None, None, None


def wait_unheard(marks):
    """The wait in a seat's record `marks` that is over, until the seat has heard so; else None."""
    wait = marks.get("wait")
    return wait if isinstance(wait, dict) and wait.get("over") and not wait.get("told") else None


def unheard(mine):
    """Whether an ending among `mine`, the runs of a seat nobody is in, waits for it to hear and
    is its to decide.  A line typed and never seen sent went with the composer it stood in."""
    return any(handback.undelivered(state) and not handback.routine_ending(state)
               and not handback.ending_rides(state) for _, state in mine)


def news_owed(name, mine, read=True):
    """What ak still has to type into that seat, as its reason, or None (`_news_owed`)."""
    return _news_owed(name, mine, read)[1]


def own_runs(name, records):
    """That seat's own (run_dir, state) pairs among `records`: the runs launched from it."""
    return transitions.runs_by_seat(records).get(name, [])


def resumes_itself(state, at):
    """Whether that run is unfinished and resumes itself.  `stalled` is the exception, as in
    the stop hook's `parked`: `going` counts it, but only `ak run resume` moves one."""
    return transitions.going(state, now=at) and state.get("state") != "stalled"


def parked_runs(mine, index, at):
    """Those of `mine` parked with no scheduled resume, which nothing but the owner moves: an
    ending still in the owner's tally, a stalled run, a merge wait only its age turned away."""
    from . import menu as menu_mod    # the menu imports this module
    return [(run_dir, state) for run_dir, state in mine
            if (state.get("state") in ("error", "exhausted")
                and menu_mod.v5o_needs_look(state, index=index, now=at))
            or (state.get("state") == "stalled" and transitions.unfinished(state, index=index))
            or (state.get("state") == "waiting" and not transitions.going(state, now=at)
                and transitions.tick_admission({**state, "finished_at": at}, now=at)
                and not transitions.is_superseded(state, None, index, merged_only=True))]


def owes_work(name, mine, index, at):
    """Whether that seat still owes work: a question or a watcher's alert still standing, what
    keeps any resting seat the owner's (`still_owed`), an ending or a wait's end yet unheard, or
    a run of its own that does (`runs_owe`).  It keeps a seat nobody is in the owner's, and,
    beside what it was cut off owing (`cut_off`), brings one back after a reboot.  The done check
    its finished plan owes is none of it: only the seat's own `ak plan` makes one, so a seat
    nobody is in waits for it idle, and no reboot reopens one for it."""
    from . import job as jobs
    return bool(notify.last(name) or still_owed(name, stopped=False, check=False) is not None
                or wait_unheard(seat_read(name)) or unheard(mine)
                or look.once("pending job handbacks", jobs.pending_handbacks).get(name)
                or runs_owe(mine, index, at))


def runs_owe(mine, index, at):
    """Whether a run of `mine`, a seat's own (run_dir, state) pairs, is going, parked, or ended
    with nobody yet deciding it (the tally's own `needs you`).  `index` is their supersession
    index."""
    from . import menu as menu_mod    # the menu imports this module
    return bool(parked_runs(mine, index, at)
                or any(resumes_itself(state, at) or transitions.unfinished(state, index=index)
                       or menu_mod.v5o_needs_look(state, index=index, now=at)
                       for _, state in mine))


def work_live(name, records=None, mine=None, index=None):
    """The line saying that seat's work is done, else None: its plan is finished
    (`plan.finished`), and no run of its own owes work (`runs_owe`) or awaits its live check
    (`awaiting_live`).  Nothing a wait names can bring it more: its wait is over
    (`wait_over`), a new one is refused (`wait_main`), and a gone seat is not reopened to hear
    so (17 Oct).  A merge whose health window ran out, or whose project has no `health:`, holds
    nothing, so the line calls live only what each merge's `live_at` confirms.  Its own runs
    (`mine`) and their supersession `index` are the caller's where it has them, else come from
    run records, the caller's where it read them, read only once the plan is finished."""
    from . import menu as menu_mod    # the menu imports this module
    from . import plan as plan_mod
    if not plan_mod.finished(name):
        return None
    if mine is None or index is None:
        try:
            records = menu_mod.run_records() if records is None else records
        except (config.Error, OSError, ValueError):
            return None
        mine = own_runs(name, records) if mine is None else mine
        index = transitions.supersession_index(records) if index is None else index
    at = time.time()
    if runs_owe(mine, index, at) or any(awaiting_live(state, now=at) for _, state in mine):
        return None
    merged = [state for _, state in mine if state.get("merged")]
    if not merged:
        return "your plan is done"
    if unconfirmed := sum(not state.get("live_at") for state in merged):
        return (f"your plan is done; live status is unconfirmed for {unconfirmed} of its "
                f"{len(merged)} merged changes")
    return "your plan is done and its merged changes are live"


def done_unprompted(name, records=None, mine=None, cfg=None, harness=None, found=None, index=None):
    from . import plan as plan_mod
    done_at = plan_mod.path(name).stat().st_mtime if plan_mod.finished(name) else None
    if (done_at is None or config.name_owed(name) or waiting_on(name)
            or prompted_since(name, done_at) or any(t > done_at for t in notify.owner_said(name))):
        return False
    # A prompt before the final plan write still owns its turn until that turn ends: a
    # refusal or error in it is recovered as for any live seat, not left as done.  Its last
    # look stands, unless its effective fact has spoken since, as in `_cut_line`: a card
    # its harness recorded settled before its async hook lands still ends the turn, and a
    # fact older than the look never replaces it.
    if harness is None:
        try:
            harness = seat_model(cfg if cfg is not None else config.load(), name)[0]
        except config.Error:
            harness = None
    if harness:
        looked = found or seat_read(name)
        try:
            hooked, event, _text, when = hook_state(harness, seat_fact(name, harness))
        except config.Error:
            hooked, event, when = None, None, None
        seen_at = _stamp(looked.get("hooked_at"))
        if when is not None and (seen_at is None or when > seen_at):
            looked = {"state": hooked, "hooked": hooked, "hooked_at": when,
                      "hooked_event": event}
        if (_turn_in_flight(harness, looked)[0] or looked.get("state") == "asking"
                or looked.get("hooked") == "asking"):
            return False
    census = run_record.runs() if records is None and mine is None else records
    if index is None and census is not None:
        index = transitions.supersession_index(census)
    return not runs_owe(own_runs(name, census) if mine is None else mine, index, time.time())


def refusing_login(run_dir, state):
    """The login that keeps refusing a run that has not ended (`login_refusals`), else None."""
    return login_refusals.owed(run_dir) if state.get("state") in run_record.GOING else None


def asks_on(name):
    """Whether an alert of ak's goes on asking that seat's owner though they open it or a turn
    begins there, until a look finds its cause over: a safety check refused its last turn
    (`heard`), or a login keeps refusing a run of its."""
    from . import menu as menu_mod    # the menu imports this module
    return "heard" in (load_state()["stalls"].get(name) or {}) or any(
        refusing_login(run_dir, state) for run_dir, state in own_runs(name, menu_mod.run_records()))


def owed_login(run_dir, state):
    """The login a run waits on its owner for, else None: one it parked on that the tick has
    not found back yet, and one that keeps refusing it."""
    if state.get("state") == "waiting_login" and not state.get("login_back_at"):
        return state.get("waiting_for")
    return refusing_login(run_dir, state)


def _first_parked(parked):
    def since(state):
        ended = state.get("finished_at")
        return ended if run_record.finite_number(ended) else None

    run_dir, state = min(parked, key=lambda pair: since(pair[1]) or 0)
    return run_dir, state, since(state)


def _session_state(name, at, session, cfg, records, number, run_numbers, index, silent_map,
                   found, harness, auth_out, gh_out, token_out, menu_mod, run_mod,
                   terminal_mod, stalls, mine, card=False, paused=False, for_bar=None):
    """The ladder itself, top rung first, from the facts its caller gathered.

    The seat's own runs are gathered before the first rung, because a login the top rung
    reports may be one a run of this seat's parked on rather than the seat's own.
    """
    from . import status as status_mod    # status imports run, which imports this module
    from . import plan as plan_mod
    # Runs it could not read are no evidence of an empty seat: `work_live`, `done_unprompted` and
    # the word `done` never decide on them.
    unread = mine is None and records is None
    if records is None and (mine is None or index is None):
        for _ in range(2):      # a scan that failed may read on a second try
            try:
                records = menu_mod.run_records() if for_bar is None else menu_mod.seat_records(name)
                unread = False
                break
            except (config.Error, OSError, ValueError):
                records = []
    if mine is None:
        mine = own_runs(name, records)
        if for_bar is not None and not unread:
            # The bar's tasks belong to the same reading as the word beside them.
            for_bar["mine"] = mine
    # 1. a login expired: the seat cannot move and only he can move it.  What decides it for
    # this seat is its harness's own `auth seat` verb, as the last tick asked it -- never the
    # pane, which a queued input redraws between ticks, and which is how `needs login` and
    # `moving again` used to take turns all night.
    out = logged_out(harness, auth_out)
    if out and not several_logins(cfg := config.load() if cfg is None else cfg, seat_model(cfg, name)[1]):
        return {"word": "needs you", "reason": login_reason(harness), "since": out.get("at")}
    last = notify.last(name)
    # 1a. ... and a run of this seat's parked on one is the same news about a login he has to
    # go and fix.  The run being parked is the evidence: nothing here re-asks the verb for it,
    # because the tick that can answer is the one that unparks it, and until it does the work
    # is stopped whatever any record says.  A run the tick has already found the login back
    # for is not that news -- it is being resumed, and saying `login expired` at it would
    # send him to `/login` for something he has -- unless that login keeps refusing it.
    parked = [(run_dir, state) for run_dir, state in mine if owed_login(run_dir, state)]
    if parked:
        run_dir, first, since = _first_parked(parked)
        return {"word": "needs you", "reason": login_reason(owed_login(run_dir, first)),
                "since": since}
    # 1b. ... and the one login no harness owns, on every seat, as a dead worker token (1c):
    # while gh is logged out the tick reads no pull request and the next run to deliver
    # fails, whichever seat it is.  The remedy is install.sh's GH_LOGIN, which asks nothing
    # but the one-time code.
    if gh_out:
        return {"word": "needs you",
                "reason": "GitHub is logged out: run `gh auth login -p https -w`",
                "since": gh_out.get("at")}
    # 1c. a worker token is dead: every session reads it, on any harness, because any
    # seat's next turn on it fails.  The tick asks the `auth` verb once a day and keeps the
    # answer; a replaced file has a new date, which is what ends the episode.  One card per
    # episode falls out of the cards rule, which keys episodes on the word.  One that only
    # nears its day stands under the ak screen's usage instead (`token_standing`).
    reason, since = token_alert(token_dead(token_out))
    if reason:
        return {"word": "needs you", "reason": reason, "since": since}
    # 1d. a question on its screen, even during a turn: that needs the owner, whatever its runs
    # are doing, and its card is held back while they are in the seat by the card rule itself.
    # Typed text nobody sent is no word of its own: `unsent` carries it.  A seat
    # nobody is in has no screen, so its record is history.
    gone = any(session.get(key) for key in orch.CLOSED)
    # A seat waiting for its usage to come back was refused mid-turn: whatever its screen
    # shows, no turn is in flight until ak resumes it (3b).
    record = {} if gone else seat_read(name)
    marks = {} if gone or seat_closed_by_owner(name) else record
    waiting = marks.get("usage_wait")
    # One no limit cut off, its work done and nothing left to tell it, has nothing the
    # usage would continue, so it keeps its own word.  The owner, 2 Nov 2026: "Out of usage should
    # be when there is no more usage from the provider to continue."
    if (waiting and waiting.get("until") and not waiting.get("continue")
            and not unread and work_live(name, records, mine, index)
            and not _news_owed(name, mine, bool(found.get("authority")), record)[1]):
        waiting = None
    # A sign-in dialog over a login that ended asks for that sign-in: its wait says so.
    signing_in = found.get("login") and (marks.get("usage_wait") or {}).get("signed_out")
    if harness and not gone and found.get("state") == "asking" and not signing_in:
        # A screen rule with an `answer` is a menu ak puts away itself (`dismiss`), so it reads
        # `working` while less than `TICK_HUNG` has passed since `began` and no pass's key left
        # this reading standing (`stood == [rule_key, began]`; legacy seats get no key and stay
        # `needs you`).  `TICK_HUNG` reuses ak's one bound on a hung tick (9.8% of gaps in
        # watch.log ran past 185 s, up to 436 s; not a shorter wait of its own a slower tick
        # outruns).  The owner, 19 Nov 2026: "seems like a bug in ak, where this shows needs
        # you even through its just asking what I want to do. Should always pick stop and wait
        # for limit to reset"; 26 Nov 2026: "All should work the same way with ak."; 6 Dec 2026,
        # on a pass that comes late: "Keep trying for exact"; 7 Dec 2026, asked whether `TICK_HUNG`
        # may stay as the net for a menu no key of ak's reaches (no pass running, or tmux taking
        # none for its pane), which would otherwise read `working` with nobody told: "Keep
        # 30-minute net".  Not chosen: `dismiss` writing a
        # record of its own (4 Dec 2026) or its own reads deciding what stood (6 Dec 2026) -- a
        # capture timing out at the deadline, an older read clearing a newer record; the mark in
        # the classifier's reading (6 Dec 2026) -- an unlocked typing preflight overwrote it;
        # `word` and `word_from` deciding (6 Dec 2026) -- a login's `needs you` passed to an
        # untried menu, and telling readings apart grew a pane id in every reading.
        # Paused, no tick sends that key until play, so at any age the menu is no question of his.
        began, key = _stamp(found.get("began")), found.get("rule_key")
        stood = key is not None and began is not None and record.get("stood") == [key, began]
        closes = (found.get("answerable") and not session.get("legacy") and not stood
                  and began is not None and (paused or at - began < TICK_HUNG))
        if closes and not paused and not owner_question(last):
            return {"word": "working", "reason": "closing a menu ak answers itself",
                    "since": began}
        asked = " ".join(str(found.get("evidence") or "").split())
        # Carry the decided source only for card confirmation so notify never re-queries state.
        source = (screen_question(harness, session, found) if card and found.get("authority") == "screen"
                  else _current_question(name, harness, found, asked)
                  if card and found.get("authority") == "hook" else {})
        if source is not None and not closes:
            return {"word": "needs you", "since": found.get("began"), "question": True,
                    **source, "reason": source.get("reason", asked) or "waiting for you"}
        # Every form the look saw has closed since: the turn that asked them runs on, as
        # `classify` reads an answered question.
        if source is None:
            found = {**found, "state": "working", "hooked": "working"}
    if harness and not gone and (hidden := _hidden_question(name, harness, found)):
        return {"word": "needs you", "reason": hidden[0] or "waiting for you",
                "since": hidden[1], "question": True, **(hidden[2] if card else {})}
    if harness and not gone and not waiting and (clipped := _clipped_question(name, harness, found, record)):
        return {"word": "needs you", "reason": clipped[1] or "waiting for you", "since": found.get("began"),
                "question": True, **({"question_source": "clipped", "question_rule": notify.QUEUED_RULE,
                                      "question_ids": clipped[0]} if card else {})}
    # Codex runs no hook where a turn fails: the one its owner was told of (`safety_held`, `health`)
    # is over, and its last, until a hook is heard later than any was by then (`config.heard_at`
    # only grows).  What they were told is then of no turn any more, until a look takes it back or
    # finds that later turn refused too.
    stall = standing(name, stalls.get(name))
    heard = stall.get("heard")
    refused = heard is not None and (_stamp(found.get("hooked_at")) or 0) <= heard
    if heard is not None and not refused and last and last.get("watcher"):
        last = None
    given_up = stall, standing(name, record.get("usage_refusal"))
    handed_over = any(each.get("told") for each in given_up)
    if turned_since(harness, name, last, *given_up):    # the next look takes it back (`health`)
        handed_over = False
        if last and gave_up(last):
            last = None

    def turn():
        """2b. a turn in flight, which only a seat somebody is still in has a screen to show"""
        if not harness or gone or waiting or refused:
            return
        flight, began = _turn_in_flight(harness, found)
        # The relaunch supplied the first prompt even if the last look still shows
        # the old composer. A subsequent hook or observed stop supersedes that launch.
        mark = marks.get("midturn")
        if not flight and isinstance(mark, dict) and mark.get("launched"):
            began = _stamp(mark.get("at"))
            flight = began is not None and began > max(_stamp(found.get("hooked_at")) or 0,
                                                       _stamp(marks.get("stop_said_at")) or 0)
        # One that failed on an error ak types past no longer is over too, where no hook says that one failed.
        if (handed_over and heard is None and found.get("hooked") == "working"
                and not marked_events(harness, "failed")):
            return
        if flight:
            long = (isinstance(began, (int, float)) and not isinstance(began, bool)
                    and at - began > TURN_SECS)
            return {"word": "working", "since": began, "reason":
                    f"turn running {terminal_mod.format_age(at - began)}" if long else ""}

    # ... and so is a question it asked with `ak notify needs` that nothing has answered: it is
    # `needs you` from then on, paused or not, whatever turn runs and whatever its runs do.
    # A seat nobody is in names its number below, and a watcher's own alert about the seat
    # waits for its prompt (rung 5).
    if not gone and owner_question(last):
        source = ({"question_source": "chat", "question_ids": notify.notice_question_ids(last)}
                  if card else {})
        in_turn = bool(turn()) and not _background_wait(harness, found)
        return {"word": "needs you", "reason": " ".join(str(last["text"]).split()),
                "since": last.get("time"), "question": True,
                **({"in_turn": True} if in_turn else {}), **source}
    # ... and so is a move to another account that failed: no wait ends it by itself, so
    # neither its runs nor its `ak wait` going says he was not needed.
    if waiting and not waiting.get("until"):
        return {"word": "needs you", "reason": waiting["reason"], "since": waiting["since"]}
    # ... and so is a seat ak could not reopen over a run of its own still going: it tries once
    # per death (`revive_seats`), so the run going says nothing moves the seat back but the owner.
    # One the owner closed since is no failure: rung 4 has it.
    left = seat_read(name) if gone else {}
    if (failed := left.get("unopened")) and not left.get("closed_by_owner"):
        return {"word": "needs you", "reason": failed["text"], "since": failed["at"]}
    # The owner, 21 Dec 2026: "pause and play is good".  What only they can settle is above.
    if paused and not gone:
        return {"word": "paused", "reason": "nothing new starts until play", "since": None}
    # So is a turn a safety check refused, whatever its runs, its `ak wait` and its usage do.
    if refused and last and not gone:
        return {"word": "needs you", "reason": " ".join(str(last["text"]).split()),
                "since": last.get("time")}
    # What ak moves in the seat besides what it waits on, each read at its own rung below.

    def done():
        """`done_unprompted`, which runs it could not read never prove"""
        return not unread and done_unprompted(name, records, mine, cfg, harness, found, index)

    def usage():
        """3b. its subscription ran out and ak resumes it, or moves it to another account"""
        if waiting and not done():
            until = waiting.get("until")
            return {"word": "out of usage" if until else "working", "reason": waiting["reason"],
                    "since": waiting["since"], "resumes_at": until}

    def retry():
        """3c. its turn stopped on an error the tick types it back past"""
        error = found.get("stall") or (
            "its login works again" if found.get("login") and stall.get("kind") == "login"
            and not stall.get("nudged_at") else None)
        if (error and not gone and not session.get("legacy")
                and not seat_closed_by_owner(name) and not handed_over and not done()):
            return {"word": "working", "reason": f"retrying: {error}",
                    "since": found.get("began")}

    def telling():
        """5. ak still has a line to type into it at its next quiet prompt"""
        if gone or found.get("state") not in ("at_prompt", "draft"):
            return None
        word, reason, bar = _news_owed(name, mine, bool(found.get("authority")), record)
        return reason and {"word": word, "reason": reason, "since": found.get("began"),
                           **({"bar": bar} if bar else {})}

    # 2. a run of its own is unfinished and resumes itself: the seat is working.
    going = [(run_dir, state) for run_dir, state in mine if resumes_itself(state, at)]
    if going and not usage():
        going.sort(key=lambda pair: (pair[1].get("started_at") or 0, pair[0].name))

        def quiet(run_dir, state):
            """How long this run has gone without a write, from one draw's map or from disk."""
            if silent_map is not None:
                return silent_map.get(run_dir.name)
            return menu_mod.silent_for_run(run_dir, state, now=at)

        silent = next((triple for triple in
                       sorted(((d, s, quiet(d, s)) for d, s in going),
                              key=lambda triple: triple[0].name) if triple[2]), None)
        newest = silent[:2] if silent else going[-1]
        parts = [f"{len(going)} running"]
        if silent:
            parts.append(f"silent {silent[2]}")
        title = " ".join(str(newest[1].get("title") or newest[0].name).split())
        if title:
            parts.append(title)
        starts = [s.get("started_at") for _, s in going
                  if isinstance(s.get("started_at"), (int, float))
                  and not isinstance(s.get("started_at"), bool)]
        reason = (status_mod.parked_line(newest[1]) if transitions.landing_line(newest[1])
                  else " · ".join(parts))
        return {"word": "working", "reason": reason, "since": min(starts) if starts else None}
    # 2a. ... or it ended its turn on `ak wait`, and what it named is not over yet: a wait whose
    # end reopens no seat the owner closed (`wait_over`), which rests below
    wait = waiting_on(name, None if gone else record)
    if wait and not usage() and not (gone and seat_closed_by_owner(name)):
        return {"word": "working", "reason": f"waiting on {wait['on']}", "since": wait["at"]}
    # 2b. a turn is in flight: the seat is working, parked run or not.  Only a seat
    # somebody is still in has a screen to read.  The parked run below keeps its
    # word for the quiet prompt, but a turn answering him outranks it: the other
    # way round the word swung with every turn and each swing sent a new card.
    if gone:
        found = {}
    if moving := turn():
        return moving
    # 3. ... or a run of its own is parked with no scheduled resume: then it is
    # him the run waits for, only while the same ending still counts in his tally.
    # An acknowledged, handed-back, superseded or aged-out error is nobody's new
    # question. An exhausted run the tick cannot resume is no ending: told or old, it
    # stays unfinished until he resumes or stops it, so it is his -- by the tally's own
    # test, which no hand-back or age ends, or rung 5 would call it recovering --
    # unless a later merged run replaced it, which ends the question outright.  So is
    # a stalled run, and a merge wait only its age turned away: nothing told him, and
    # nothing but him will move it.
    # A gone seat still names its own number below instead: the number
    # is the way back to the run, never the run itself.
    if index is None:
        index = transitions.supersession_index(records)
    parked = parked_runs(mine, index, at)
    if parked and not gone:
        run_dir, first, since = _first_parked(parked)
        name, reason = run_dir.name, handback.handback_reason(first)
        if first.get("state") == "stalled":
            # from its id, never its error: a long step cuts the command in that one short
            reason = f"run {name} stalled: resume it with `ak run resume {name}`"
        elif first.get("state") == "waiting":
            reason = f"run {name} waits to merge: {reason}"
        else:
            reason = (status_mod.parked_line(first, name, now=at)
                      or f"run {name} parked: {reason}")
        return {"word": "needs you", "since": since, "reason": reason}
    # 3b. ... or its subscription ran out and ak resumes it when the usage comes back, or on
    # another account sooner: nothing moves until then unless he moves it, so it is out of
    # usage until when it comes back (`resumes_at`) -- and nothing on him outranked it above.
    # A move to another account that failed is retried: working.
    if moving := usage():
        return moving
    # 3c. ... or its turn stopped on an error the tick types it back past (`health`, or
    # `seat_account` for a bare 429): it moves on without the owner until the tick gives
    # up and tells them (`told`), so it is working.  A legacy seat the tick never types into.
    # The error is its own look's (`stall`), so a turn since -- the retry's or the owner's --
    # answers it as soon as the screen does.  Its harness's login words are the tick's: it
    # records them (`stalls`, kind `login`) once that login works again and types past them
    # once, so while the look still shows them (`login`) they are working only until it has.
    if moving := retry():
        return moving
    # 3a. ... or a run of its own merged and its project has yet to prove itself live: ak's own
    # probe, read every tick (`awaiting_live`), so the stop hook, this word and the card it
    # decides agree that nothing here is his.  Only where nothing below is his either: a run
    # parked or undecided (the hook's `unfinished`, which it puts first), a watcher's alert, or
    # a seat the owner closed (which rests below so waiting hand-backs stay visible; a live
    # check reopens no closed seat) keeps the word the rungs below give it.
    pending = [state for _, state in mine if awaiting_live(state, now=at)]
    if pending and not (
            parked or any(transitions.unfinished(state, index=index) for _, state in mine)
            or last or (gone and seat_closed_by_owner(name))):
        newest = max(pending, key=lambda state: state.get("finished_at") or 0)
        title = " ".join(str(newest.get("title") or newest.get("run_id") or "").split())
        return {"word": "working", "reason": f"waiting on the live check · {title}".rstrip(" ·"),
                "since": min(state["finished_at"] for state in pending)}
    finished = None if unread else plan_mod.finished(name)
    # 4. nobody is in it: its number is the way back into the conversation.  A seat the
    # owner closed is `idle`: he ended it, so nothing in it is his to unblock, and a hand-back
    # waiting on it waits for him to want it back; one that went on its own is the owner's
    # only while it owes work (`owes_work`).
    # An ended run is its orchestrator's to act on -- the run handed its ending back to
    # the seat that launched it -- so no reason ever says `press r` or names a run.
    if gone:
        if number is None:
            number = next((n for n, s in enumerate(orch.listing(reconcile=False), 1)
                           if s["name"] == name), None)
        where = "its number" if number is None else number
        # a harness that cannot prove which conversation this seat owned says so itself,
        # and that sentence is the rest of the reason -- it is what the number will do
        restart = session.get("restart")
        told = " ".join(restart.split()) if isinstance(restart, str) else ""

        # the flag outlives delivery: only an ending still owed its seat waits for it
        from . import job as jobs
        waiting = (sum(1 for _, st in mine if handback.undelivered(st))
                   + len(look.once("pending job handbacks", jobs.pending_handbacks).get(name, ())))

        def closed(reason):
            count = f"{waiting} hand-back{'s' * (waiting != 1)} waiting" if waiting else ""
            return " · ".join(filter(None, (reason, count, told)))

        # One the owner closed rests: they closed it, and nothing in it is asking them anything.
        if seat_closed_by_owner(name):
            return {"word": "idle", "since": None,
                    "reason": closed(f"{OWNER_CLOSED_REASON}: reopen it from past sessions")}
        # One that went on its own is the owner's while it owes work: no ending is typed into a
        # seat nobody is in, so nothing moves it until it is opened.  With nothing owed it says
        # done where its plan is finished, or rests.
        reason = closed(f"session closed: press {where} to reopen")
        if owes_work(name, mine, index, at):
            return {"word": "needs you", "since": None, "reason": reason}
        if not finished:
            return {"word": "idle", "since": None, "reason": reason}
    # 5. at its prompt with nothing running: a watcher's alert, a question on its screen, or
    # nothing at all
    if last:
        return {"word": "needs you", "reason": " ".join(str(last["text"]).split()),
                "since": last.get("time")}
    asked = " ".join(str(found.get("evidence") or "").split()) if found.get(
        "state") == "asking" else ""
    if asked:
        return {"word": "needs you", "reason": asked, "since": found.get("began")}
    # ... or ak still has a line to type into it, at its next quiet prompt: that line moves it,
    # not the owner, who was paged `stopped with work open` while the line waited behind
    # their own unsent text (19 Oct 2026).  An active revive (`owed_lines`) is `working`, while a
    # wait, run or job result awaiting delivery at a quiet prompt leaves the seat `idle` until
    # it goes in.  `classify` offers `at_prompt` with no `authority` for a screen nobody can read,
    # which takes no line yet (`_news_owed`).
    if moving := telling():
        return moving
    # Nothing running, asked or owed: a plan whose every line is proven is done, which ak reads
    # and nobody declares (owner, 19 Oct 2026); otherwise the seat rests and nothing on it is
    # the owner's to do -- a new seat, a conversation, a turn the owner stopped.
    owed = still_owed(name, found.get("interrupted"))
    if owed is not None:
        line = owed.partition(": ")[2]
        if line and goes_back(name, harness, found, session, stalls):
            return {"word": "working", "since": found.get("began"),
                    "reason": f"going back to its open work: {line}"}
        return {"word": "needs you", "since": found.get("began"), "reason": owed}
    if finished:
        # a run still undecided waits on him: the stop hook's third stop stands on it
        if index is None:
            index = transitions.supersession_index(records)
        undecided = next(((d, s) for d, s in mine if transitions.unfinished(s, index=index)), None)
        if undecided:
            return {"word": "needs you", "since": found.get("began"), "reason":
                    f"run {undecided[0].name} parked: {handback.handback_reason(undecided[1])}"}
        # A visit ends nothing: only new work does.  Resting after a visit, the seat read `done`
        # again whenever the owner was in it, two changes of word with nothing said (owner,
        # 13 Nov 2026).
        return {"word": "done", "reason": " ".join(finished.split()), "since": found.get("began")}
    return {"word": "idle", "reason": "", "since": found.get("began")}


MAX_BYTES = 8000        # tmux refuses one command past 16 KiB, and a typed line goes in whole
def longest():
    """The most characters a typed line may hold: one every harness shows whole in its composer
    (`[screen] folds_over`), so the line read back there is the line typed, whichever harness
    the seat runs; read off the manifests alone, so building a line needs no config."""
    folds = [screen(name)["folds_over"] for name, _ in config.manifests()]
    return min([fold for fold in folds if fold] or [MAX_BYTES])


def too_long(line):
    """Why `line` is more than a typed line may hold, else None."""
    most = longest()
    if len(line) > most or len(line.encode("utf-8")) > MAX_BYTES:
        return (f"{len(line):,} characters is more than a composer shows whole ({most:,}); "
                "write the rest to a file and name its path")
    return None


def waiting_on(name, marks=None):
    """That seat's own `ak wait`, while the pull request, run or job it names is not over, or
    the date it names has not come; else None.

    The wait is the seat's word, kept in its record's `wait` by `ak wait` and dropped by its
    next `ak notify`.  Only the tick's wait pass (`wait_over`) asks GitHub, the run's record or
    the clock whether what it names is over, and writes that down on the wait as `over` the
    moment it sees it; this reads that mark and nothing else, so the ladder, the stop hook and the
    tick's `stop_nudge` cost no network and decide the same.  A wait marked over counts for
    nothing afterwards, and only a new `ak wait` is a new wait.
    """
    wait = (seat_read(name) if marks is None else marks).get("wait")
    if (not isinstance(wait, dict) or wait.get("over") or wait.get("kind") not in WAIT_KINDS
            or not isinstance(wait.get("on"), str)):
        return None
    at = _stamp(wait.get("at"))
    # a date says until when, in the seat's own words as it typed them
    on = f"{wait['on']} until {wait.get('until')}" if wait["kind"] == "until" else wait["on"]
    return {"on": on, "kind": wait["kind"], "at": at, "since": at}


def waited_on(name, *facts):
    """That seat's `ak wait` where it names one of `facts`, a run or its pull request, and the seat
    has yet to hear its end; else None."""
    wait = seat_read(name).get("wait")
    if not (isinstance(wait, dict) and wait.get("kind") in WAIT_KINDS
            and wait.get("kind") != "until" and not wait.get("told")):
        return None
    targets = {wait.get("on"), wait.get("run"), transitions.pr_key(wait.get("on"))} - {None}
    if any(fact and (fact in targets or transitions.pr_key(fact) in targets) for fact in facts):
        return wait
    return None


def started_fresh(name, *facts):
    """FRESH_NOTE where that seat's wait on one of `facts` brought it back without its conversation
    (`wait_over`), for the line that tells it of the fact; else nothing."""
    over = (waited_on(name, *facts) or {}).get("over")
    return FRESH_NOTE if str(over).endswith(FRESH_NOTE) else ""


def due(date):
    """The moment an `ak wait until` DATE comes, or None where it is no such date."""
    for form in DATES:
        try:
            return time.mktime(time.strptime(date, form))
        except (TypeError, ValueError, OverflowError):
            continue
    return None


def date_came(on, date):
    """What ends an `ak wait until DATE` on `on`, in the seat's words."""
    return f"{date}, the date you set for {on}, has come"


def wake_line(over):
    """The one line a seat hears when its wait is over: one line, whatever gh said over
    several, as a newline typed is a key of its own."""
    return f"{' '.join(str(over).split())}; your wait is over. Decide the next step."


def clock(variable):
    """Unix seconds now, as a wait's date (`AK_WAIT_CLOCK`) or an owed line's typing
    (`AK_OWED_CLOCK`) is read against.  An answer key names its clock in `variable`, a file of
    Unix seconds read anew each time, so it reaches whatever program the key runs and moves
    between commands; unset, the real clock."""
    path = os.environ.get(variable)
    return float(Path(path).read_text()) if path else time.time()


def wait_fact(wait):
    """(whether what that wait names is over, the one line saying how, the run whose ending
    that is or None): a run once it is no longer going, a pull request once it is merged
    (by the run landing it, if one did) or closed, or
    while open, once no run reviewing or landing it is going (the last to end since the wait
    began), a job once its receipt says it finished, or a date once it has come.  (None, why,
    None) where nothing can say yet: `wait_over` leaves the wait as it is
    while that is the owner's login to fix, and for UNREAD_TICKS ticks otherwise."""
    on = wait.get("on")
    if wait.get("kind") == "until":
        # a record no date is read from ends at once: no seat stands on it for good
        if clock("AK_WAIT_CLOCK") < (due(wait.get("until")) or 0):
            return False, "", None
        return True, date_came(on, wait.get("until")), None
    if wait.get("kind") == "job":
        from . import job as jobs
        job = jobs.read_job(config.JOBS / on)
        if not job:
            return True, f"job {on} is gone", None
        return (True, f"job {on} finished", None) if job.get("finished_at") else (False, "", None)
    if wait.get("kind") == "run":
        directory = config.RUNS / on
        state = run_record.read_state(directory) if directory.is_dir() else None
        if not state:
            return True, f"run {on} is gone", None
        if state.get("state") == "stalled":
            # going to the ladder, but nothing moves it except the seat: the wait is over
            return True, f"run {on} stalled: resume it with ak run resume {on}", None
        if transitions.going(state) or awaiting_live(state):
            return False, "", None
        ended = state.get("verdict") or state.get("state") or "ended"
        return True, f"run {on} ended {ended}" + (", merged" if state.get("merged") else ""), on
    data, why = gh_json(config.RUNS, "pr", "view", on, "--json", "state,number,mergeCommit")
    if not isinstance(data, dict) or data.get("state") not in ("OPEN", "MERGED", "CLOSED"):
        return None, why or "GitHub did not answer", None
    number = data.get("number")
    if data["state"] == "OPEN":
        # a run that ends without merging leaves it open, its ending may reach no seat (one
        # launched outside a seat records none), and one never sent to a run has none at all:
        # open, it waits while a wait on any going run of any seat reviewing or landing it
        # would, and one such run that would not (a stalled one) ends it with its own line
        runs = list(transitions.runs_on(pr=on))
        facts = [wait_fact({"kind": "run", "on": state["run_id"]})
                 for state in runs if transitions.going(state)]
        if not all(over for over, _, _ in facts):
            return False, "", None
        if facts:
            return facts[0]
        ended = (state for state in runs if state.get("state") in run_record.ENDED
                 and run_record.finite_number(state.get("finished_at"))
                 and state["finished_at"] >= (wait.get("at") or 0))
        last = max(ended, key=lambda state: state["finished_at"], default=None)
        return True, (f"PR #{number} is open with no ak run going on it: "
                      f"ak run --review-pr {on} --bg takes it"), last and last["run_id"]
    if data["state"] == "MERGED":
        sha = str((data.get("mergeCommit") or {}).get("oid") or "")[:12]
        # its lander may still be finishing: `merged` is written before the run's ending
        lander = next((state for state in transitions.runs_on(pr=on)
                       if state.get("merged")), None)
        if lander and awaiting_live(lander):
            return False, "", None
        return True, f"PR #{number} merged" + (f" as {sha}" if sha else ""), lander and lander["run_id"]
    return True, f"PR #{number} closed without merging", None


def wait_over(cfg, log):
    """The tick's wait pass: a seat whose `ak wait` names a pull request, run or job that is now
    merged, closed or ended, or a date that has come, or whose own work is done
    (`work_live`), is told so, once, and the wait is over.

    The fact is asked once per tick here and nowhere else, and written on the wait as `over`
    the moment it is seen, so every reader of `waiting_on` agrees from then on.  The line goes
    in through the confirmed send, only at the seat's own quiet prompt, the way a run's ending
    is handed back; a seat mid-turn is tried again next tick.  It names the fact and nothing
    else: no other seat's words, no other seat's screen.  The send that took it is written on
    the wait as `told`, so it is typed once.  A seat gone without the owner closing it is
    reopened to hear it, unless its work is done: tried again the next tick where that fails,
    twice an hour where it dies again unheard, and until then the seat reads `needs you`
    (`owes_work`).  An ending its own run or job hands back to the seat is that line already:
    none is typed for it, and the wait is told once the hand-back is in.
    """
    from . import job as jobs
    waiting = {}
    for name in config.session_records():
        wait = seat_read(name).get("wait")
        if isinstance(wait, dict) and isinstance(wait.get("on"), str) and not wait.get("told"):
            waiting[name] = wait
    if not waiting:
        return
    # every seat with a record: a closed seat's wait, or one tmux no longer lists, still ends
    # on its fact, which its ladder reads; its line reopens it unless the owner closed it
    live = {session["name"]: session for session in orch.sessions()}
    for name, wait in waiting.items():
        session = live.get(name)
        closed = session is None or any(session.get(key) for key in orch.CLOSED)
        known_kind = wait.get("kind") in WAIT_KINDS
        if known_kind and not wait.get("over"):
            over, reason, run = wait_fact(wait)
            if not over and (done := work_live(name)):
                # a stray wait no longer holds a seat whose own work is done (24 Oct)
                over, reason, run = True, done, None
            if over is None:
                log(f"WARN {name}: its wait on {wait['on']} cannot be read: {reason}")
                if LOGGED_OUT.search(reason or ""):
                    # the owner's login to fix: every seat says so (rung 1b), and the wait
                    # holds until it is fixed
                    continue
                unread = int(wait.get("unread") or 0) + 1
                if unread < UNREAD_TICKS:
                    wait_mark(name, wait, unread=unread)
                    continue
                # a fact nobody could read for this many ticks running ends the wait, said:
                # no seat stands on it for good
                over, reason, run = (True, f"your wait on {wait['on']} cannot be read ({reason})",
                                     None)
            elif not over:
                if wait.get("unread"):
                    wait_mark(name, wait, unread=0)     # read again: the misses were blips
                continue
            if not wait_mark(name, wait, over=reason, run=run):
                continue
            # the seat can clear or replace its wait just after the mark: only the wait marked
            # is told, once, and a newer one stays open
            marked = seat_read(name).get("wait")
            if not same_wait(marked, wait) or marked.get("told") or not marked.get("over"):
                continue
            wait = marked
        typed = wait.get("typed")
        if jobs._direct(typed):
            if not (wait.get("over") and _direct_mark(typed)):
                continue
            arrived = offer_arrived(name, typed, cfg, stale=lambda held: not same_wait(seat_read(held).get("wait"), wait))
            if arrived and wait_mark(name, wait, expected_typed=typed, told=time.time()):
                log(f"{name}: told that {wait['over']}; its wait is over")
            if arrived or arrived is None and not (closed and known_kind):
                continue        # a seat gone since is reopened: its harness still holds the line
        if not known_kind:
            # the record `ak wait <session>` wrote before waits named a pull request or run:
            # no fact can end it, so it is over, and there is nothing to type
            if wait_mark(name, wait, over="a wait on a session, from before ak wait named a "
                         "pull request or run", told=time.time()):
                log(f"{name}: its wait on {wait['on']} named a session; ended, as ak waits only "
                    "on a pull request or run")
            continue
        owed = False
        if wait.get("kind") == "job":
            job = jobs.read_job(config.JOBS / wait["on"])
            if job and transitions.launched_session({"launched_session": job.get("seat")}) == name:
                owed = bool(job.get("handback_pending"))
                if owed and (not closed or jobs.waits_live(job)):
                    continue
                # its line handed back, or answered by resuming the runs it told of, whose own
                # endings then tell the seat (`job.answer_job_line`)
                if (job.get("card_sent") or {}).get("kind") in ("handback", "resumed"):
                    if wait_mark(name, wait, told=time.time()):
                        log(f"{name}: its own job's notice told it that {wait['over']}; its "
                            "wait is over")
                    continue
        run = wait.get("run") and run_record.read_state(config.RUNS / wait["run"])
        if run and transitions.launched_session(run) == name:
            # its own run hands this ending back with the verdict, PR and result: that line is
            # the one the seat hears, and a second for the same ending would join it in the
            # composer (22 Oct).  A routine ending, or one said elsewhere, is not typed to it;
            # its live notice or its seat's own look tells it as the hand-back would
            ended = run.get("state") in run_record.ENDED
            owed = not handback.routine_ending(run) and (not ended or handback.owes_ending(run))
            if owed and not (closed and ended):
                continue        # the hand-back is on its way
            if (handback.already_handed_back(run) and run.get("handback_note") in (
                    None, handback.LOOKED_NOTE) or run.get("live_notified")
                    and run.get("live_note") != handback.ROUTINE_NOTE):
                if wait_mark(name, wait, told=time.time()):
                    log(f"{name}: its own run's notice told it that {wait['over']}; its "
                        "wait is over")
                continue
        if closed:
            # a seat gone on its own is reopened to hear it.  One the owner closed stays closed,
            # one out of usage wakes by itself, and one whose work is done has nothing to wake
            # for: told, it reads done
            if (seat_closed(name) or seat_closed_by_owner(name)
                    or seat_read(name).get("usage_wait")):
                continue
            if not owed and work_live(name):
                if wait_mark(name, wait, told=time.time()):
                    log(f"{name}: told that {wait['over']}, left closed: its work is done")
                continue
            now = time.time()
            back = [at for at in wait.get("reopened") or [] if now - at < DEAD_WINDOW]
            if len(back) > 1 or back and now - back[-1] < DEAD_BACKOFF:
                continue        # back twice within the hour and dead again: its number is the way in
            if not wait_mark(name, wait, reopened=[*back, now]):
                continue
            try:
                fresh = orch.ensure(cfg, name, log, saved=True) == "fresh"
            except (config.Error, OSError) as exc:
                wait_mark(name, wait, reopened=back)        # it never came back: tried again next tick
                log(f"WARN {name}: could not be reopened to hear that {wait['over']}: {exc}")
                continue
            log(f"{name}: reopened to hear that {wait['over']}")
            if fresh:
                wait = {**wait, "over": wait["over"].removesuffix(FRESH_NOTE) + FRESH_NOTE}
                wait_mark(name, wait, over=wait["over"])
            if owed:
                continue        # the next tick finds it at its prompt and hands it back
            time.sleep(INBOX_WARMUP)     # the TUI has to be listening before it is typed into
            session = orch.find(name)
            if not session or session.get("exited"):
                continue

        def receipt(mark):
            nonlocal typed      # a mark standing gives way only by its name (`wait_mark`)
            was, typed = typed, mark
            return wait_mark(name, wait, expected_typed=was, typed=mark)

        if type_at_prompt(session, wake_line(wait["over"]), log, cfg=cfg, typed=typed,
                          receipt=receipt, stale=lambda held: not same_wait(
                              seat_read(held).get("wait"), wait)):
            if wait_mark(name, wait, told=time.time()):
                log(f"{name}: told that {wait['over']}; its wait is over")


def wait_main(argv):
    """`ak wait PR_URL|RUN_ID|JOB_ID`: this seat ends its turn waiting on that fact; `ak wait
    until DATE "WHAT"`: on someone outside ak, WHAT in its own words, until DATE.

    The seat is the one `ak notify` speaks for, and the wait is written to its own record and
    nowhere else: no card, no notice.  Its next `ak wait` or `ak notify` replaces it.  A wait
    names a fact ak can read, never a session: the tick ends it when the pull request merges
    or closes, no run is going on it, the run or job ends, or the date comes, and tells the
    seat so (`wait_over`).
    One already over is refused with its fact (`wait_fact`), and a run's ending that waits for
    this seat with that ending's line, as is any from a seat whose work is done
    (`work_live`): the tick would end it at once and wake the seat for nothing.  A pull
    request the seat's own going run reviews or lands is waited on as that run, whose
    hand-back then is the one line.
    """
    if command_help.show("wait", argv):
        return 0
    until = argv[:1] == ["until"]
    if not until and (len(argv) != 1 or argv[0].startswith("-")):
        raise config.Error(command_help.COMMANDS["wait"][0])
    seat = config.current_session()
    if not seat:
        print("ak wait: no seat: run it inside an orchestrator session", file=sys.stderr)
        return 1
    if until:
        # one line: a newline typed into the seat when the date comes would be a key of its own
        date, on = (argv[1], " ".join(argv[2].split())) if len(argv) == 3 else ("", "")
        if not on or due(date) is None:
            print('ak wait: ak wait until DATE "WHAT" takes DATE as YYYY-MM-DD or "YYYY-MM-DD '
                  'HH:MM", this host\'s time, and WHAT as what you wait on', file=sys.stderr)
            return 1
        # the line that wakes the seat holds WHAT: one no composer shows whole is never typed
        if refusal := too_long(wake_line(date_came(on, date))):
            print(f"ak wait: the line waking you would be too long: {refusal}", file=sys.stderr)
            return 1
        kind, shown = "until", f"{on} until {date}"
    else:
        on = argv[0].strip()
        pull = transitions.PR_PARTS.match(on)      # the one pattern of a GitHub pull request URL
        if pull:
            kind, shown = "pr", f"PR #{pull.group(3)}"
        elif on and on not in (".", "..") and "/" not in on and (config.RUNS / on).is_dir():
            kind, shown = "run", f"run {on}"
        elif on and on not in (".", "..") and "/" not in on and (config.JOBS / on).is_dir():
            kind, shown = "job", f"job {on}"
        else:
            print(f"ak wait: {on!r} is neither a pull request URL nor a run id nor a job id; ak "
                  "waits on a pull request, run or job, never on a session (ak run status lists "
                  "them)", file=sys.stderr)
            return 1
    wait = {"on": on, "kind": kind, "at": time.time(), **({"until": date} if until else {})}
    over, why, _ = wait_fact(wait)
    if over is None:
        print(f"ak wait: gh cannot view {on}: {why}", file=sys.stderr)
        return 1
    if over or (why := work_live(seat)):
        print(f"ak wait: {why}; nothing is left to wait on", file=sys.stderr)
        if over and kind == "run":
            from . import status  # here, not at the top: it reaches watch
            # its ending, waiting for this seat, read here as its look by id reads it: typed in
            # after, it would be news the seat had already acted on (30 Oct)
            run_dir = config.RUNS / on
            state = run_record.read_state(run_dir) or {}
            for run_dir, line in status.owed_lines([(run_dir, state)], seat, True).items():
                print(f"  {line}", file=sys.stderr, flush=True)     # printed, then recorded
                handback.printed_at_look(run_dir, state)
        return 1
    if kind == "pr":
        # its hand-back says the verdict and the merge; a wait on the pull request would type a
        # second line whenever GitHub says merged before the run has saved it (24 Oct)
        own = next((state["run_id"] for state in transitions.runs_on(pr=on)
                    if transitions.going(state) and transitions.launched_session(state) == seat),
                   None)
        if own:
            wait, shown = dict(wait, on=own, kind="run"), f"run {own}, on {shown}"
    if not seat_write(seat, wait=wait):
        return 1
    print(f"{seat}: waiting on {shown}")
    return 0


def opened_now(name):
    """Record the interactive open the live states are measured against.  Never a harness's."""
    seat_write(name, opened_at=time.time())


def stuck_notice(name, harness):
    return (f"{name} ({harness}) is stuck with no progress for an hour; "
            "open the host, press this session's number, and check this session.")


def tell_stall(name, entry, text, log):
    """Their answer can win the notice lock even after the tick's last screen check."""
    with suppress(config.Error, OSError, ValueError), notify.session_lock(name):
        if not standing(name, entry):
            return False
        source = "stuck" if entry.get("kind") == "quiet" else "stall"
        since = entry.get("since", entry.get("at"))
        if notify.shaped("needs", text, session=name, event_id=f"{source}:{name}:{since}") == 0:
            return True
    log(f"WARN {name}: notification was not accepted; retry required")
    return False


def observe(entry, pane, harness, now, name=None):
    """Age the last error and conversation change separately. Did either change?"""
    side = name and side_chat(harness, pane)
    if side:
        line, ended = recorded_error_at(harness, name)
        said = {"hooked_at": hook_facts(name).get("at"), "ended": ended}
    else:
        lines = content_lines(harness, pane)
        said = "\n".join(lines)
        line = next((line for line in reversed(lines)
                     if any(says(line, mark) for mark in stalls(harness))), "")
    changed = entry.get("pane") != said
    if changed:
        entry.update(pane=said, changed_at=now)
        if not side:
            entry["since"] = now
    if "stall_line" not in entry or entry["stall_line"] != line:
        entry.update(stall_line=line, stall_at=now)
        entry.pop("reset_nudged_at", None)
        return True
    return changed


def keystroke(harness, tail):
    """What starts that seat again: a goal is resumed by its own command, a turn by a word."""
    block = config.manifest(harness).get("resume")
    if isinstance(block, dict) and block.get("key") and block.get("when"):
        if re.search(block["when"], tail, re.I):
            return block["key"]
    return CONTINUE_LINE


def asking(name, harness, pane):
    """Does that pane, with its seat's hook facts, put a question to the owner?  Read without
    writing anything, so it may be asked under the seat's typing lock."""
    return _decided_state(name, harness, pane) == "asking"


# Other readers (`ak orch why`, `ak orch list`, the menu, the tick) publish `word_from` through
# `announce_state(look=True)` without running the seat's own look (`dismiss`, `check_refusal`):
# when one publishes a new reading before the wrapper settles, checking `word_from` alone leaves
# `unseen` false and the seat waits up to three minutes for the next tick.  Measured on the
# installed ak, 1 Dec 2026, a real 0.172.0 seat with two logins, a loopback server refusing the
# first, `ak orch why` run four times a second: the refusal was drawn at P+1.93 s, `ak orch why`
# published its reading at P+1.95 to P+2.02, the wrapper checked the screen 13 times from P+2.72
# to P+61.3 with `unseen` false each time and nothing asked or parked for 61 s; without `ak orch
# why`, the wrapper's look asked at P+3.23, the first login was parked at P+4.05 and the seat ran
# on the second login by P+5.49.  The owner, 19 Nov 2026: "Obvisouly the account should switch if
# another has usage remaining. This should happen as fast as possible."; of a limit menu, the same
# day: "Should always pick stop and wait for limit to reset"; of every harness, 26 Nov 2026: "All
# should work the same way with ak."  So `hook_look` also records `looked_from`, and a pane is
# unseen where its reading differs from either `word_from` or `looked_from`.
def unseen(launched, harness, pane):
    """Does that pane read otherwise than what the seat's published word was decided from
    (`word_from`) or what the seat's own look last acted on (`looked_from`)?  Read as a look reads
    it (`observed`), writing nothing."""
    try:
        name = config.resolve_session(launched)
        previous = seat_read(name)
        found = observed(name, harness, pane, previous, time.time())
        limit, asks = screen(harness)["queue_rows"], _first_asks(name, previous)
        frame = _look_frame(name, {"name": name})
        if asks and limit is not None and frame() and frame()[0] >= limit:
            # hiding none, unlike any reading published: it wakes the look that retires them
            # (`_clipped_queue`), published before them or since
            asks = [asks[0], []]
        if _question_ids(previous.get("clipped_questions")) or side_chat(harness, pane):
            found["clipped_questions"] = _clipped_queue(name, harness, pane, found, previous, frame)
    except (config.Error, OSError):
        return False
    reading = word_from(found, asks)
    return reading != previous.get("word_from") or reading != previous.get("looked_from")


def _decided_state(name, harness, pane):
    """The live state positively read off that pane, or None where nothing decides one."""
    if not pane.strip():
        return None
    try:
        previous = seat_read(name)
        found = classify(harness, pane, seat_fact(name, harness),
                         previous.get("opened_at"), previous, time.time())
    except (config.Error, OSError):
        return None
    return found.get("state") if found.get("authority") else None


def _holds_text(pane, text):
    """Is the typed line still sitting unsent in the pane's composer?"""
    needle = re.sub(r"\s+", "", text)
    if not needle:
        return False
    # The last screen rules read this far down; wrapping may split the line across rows,
    # so whitespace comes out before the comparison. Attributes come out first: a `-e`
    # capture paints the composer line this is searched for.  Only from the bottom-most
    # prompt mark down: a line the harness took is echoed just above its composer.
    region = [strip_sgr(line).strip() for line in pane.splitlines()
              if strip_sgr(line).strip()][-8:]
    at = next((index for index in range(len(region) - 1, -1, -1)
               if re.match(rf"(?:│\s*)?[{PROMPT}]", region[index])), 0)
    return needle in re.sub(r"\s+", "", "\n".join(region[at:]))


def _pane_sent(session, harness, pane, text, framed=None):
    """The typed line left the composer, or a dialog took over the screen."""
    state = (_decided_state(session["name"], harness, pane)
             if harness is not None else None)
    if state == "asking":
        # A dialog owns the screen: the line landed, and no Enter goes into it blind.
        return True
    # A wrap can put a key hint at the start of a row of the line itself. The
    # ordinary read stops there even when the frame still holds the whole line.
    whole = re.sub(r"\s+", "", text)
    if framed and whole in (framed(pane, for_enter=False) or ""):
        return False
    # read whole where the composer can be read: a long line wraps past the bottom rows, and
    # a line the harness took may be echoed above its empty composer; a box opened on its
    # scrolled top rule shows only the line's last rows
    rows = _composer_rows(harness, pane) if harness is not None else None
    if rows is not None:
        chrome, raws = screen(harness), _content_rows(pane)
        at, _ = ruled_composer(chrome, raws[-PANE_LINES:])
        shown = at is not None and _scrolled_top(chrome, raws[-PANE_LINES:][at])
        return (whole not in re.sub(r"\s+", "", "".join(rows))
                and not (shown and _shows_end(rows, whole)))
    return not _holds_text(pane, text)


def _wait_ready(ready, held):
    """Poll `ready` for SENT_WAIT: a long conversation draws a typed line slower than KEY_GAP,
    and its Enter waits for the whole of it rather than for the next tick."""
    for _ in range(int(SENT_WAIT / SENT_POLL)):
        if ready(held):
            return True
        time.sleep(SENT_POLL)
    return False


def _shown(text):
    """How a warning names a typed line: a line separator is no key, so typed as it is, and
    would end the log's line, one warning read as two."""
    return " ".join(text[:60].splitlines())


def _reads_undrawn(pane, harness, lines):
    """Does that pane, read as `lines` (`composer_lines`), show the seat's own composer empty?"""
    return lines == [] and not side_chat(harness, pane)


def _wait_framed(session, held, harness, pane, text, read, undrawn):
    """Wait once more while the last prefix holds or grows. Return the check a newer
    capture must pass too. A wrapped prefix can already match the line's ending.
    `undrawn` says every poll so far read the composer empty: with the line's keys still
    unread, its harness is only slow to take them, and the prefix may start as none."""
    def draft(pane, *, initial=False):
        if not pane or side_chat(harness, pane):
            return None
        # Once the draft grows past the screen rule's window it may see only
        # the prompt's footer. The frame must still show every row of text.
        state = _decided_state(held, harness, pane)
        if state == "draft" or not initial and state == "at_prompt":
            return read(pane)

    def ready(pane):
        # Keys unread beside a line drawn whole are not the line's: Enter would follow them.
        return draft(pane) == whole and not (undrawn and pane_unread(session))

    whole = re.sub(r"\s+", "", text)
    prefix = "" if undrawn else draft(pane, initial=True)
    if undrawn:
        if not pane_unread(session):
            return None
    elif not prefix or prefix == whole or not whole.startswith(prefix):
        return None
    for _ in range(int(SENT_WAIT / SENT_POLL)):
        pane = pane_text(session)
        shown = draft(pane)
        if not shown and not prefix and _reads_undrawn(
                pane, harness, composer_lines(held, session, text, harness=harness, pane=pane)):
            shown = ""
        elif not shown or not shown.startswith(prefix) or not whole.startswith(shown):
            return None
        if shown == whole:
            return ready if ready(pane) else None
        prefix = shown
        time.sleep(SENT_POLL)
    return None


def _no_enter(held, text, log):
    """A screen ak cannot read looks like this too: on 26 Nov 2026 a line sat four
    minutes over a row its adapter did not know, and the log held nothing."""
    log(f"WARN {held}: its composer does not read as the line typed, so no Enter: {_shown(text)}")
    return False


def _wait_sent(session, harness, lines, framed=None):
    """Poll the pane for SENT_WAIT; True where every line an Enter went on left the composer in
    time: one still there may not have been taken, whatever became of those beside it."""
    for _ in range(int(SENT_WAIT / SENT_POLL)):
        pane = pane_text(session)
        if all(_pane_sent(session, harness, pane, line, framed) for line in lines):
            return True
        time.sleep(SENT_POLL)
    return False


_UNREAD_TIMEOUT = threading.local()     # tighter ceiling when called inside a timed wait (`dismiss`)


def pane_unread(session):
    """Unread input on either tty; None where one cannot be asked, which most take for none.

    A wrapper can drain the pane's tty while its harness reads nothing from the inner one.
    Ask the kernel without taking those bytes, on the same pane and server we type into.
    """
    bound = getattr(_UNREAD_TIMEOUT, "value", None)
    try:
        rc, paths = orch.tmux_out("display-message", "-p", "-t", _pane(session),
                                  "#{pane_tty}\t#{" + orch.INPUT_TTY_OPTION + "}",
                                  socket=orch.seat_socket(session),
                                  timeout=5 if bound is None else min(5, bound))
    except (OSError, ValueError, AttributeError):
        return None
    if rc != 0:
        return None
    paths = [path for path in paths.split("\t") if path]
    unread = False if paths else None
    for path in paths:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
            try:
                if not os.isatty(fd):
                    unread = None
                else:
                    count = fcntl.ioctl(fd, termios.FIONREAD, struct.pack("i", 0))
                    if struct.unpack("i", count)[0] > 0:
                        return True
            finally:
                os.close(fd)
        except (OSError, ValueError):
            unread = None
    return unread


def pane_cursor(session):
    """The pane's physical rows and cursor as `(rows, shown, row, column)`, zero-based, or
    None if unreadable.  Even in one request a hook between commands can print, resize the
    pane or move the cursor to another conversation on the same row.  Frame the capture with
    the cursor and pane size at both ends, keeping even the first and last blank rows."""
    pane = _pane(session)
    record = "<cursor #{cursor_flag} #{cursor_y} #{pane_height} #{cursor_x} #{pane_width}>"
    said = ("display-message", "-p", "-t", pane, record)
    rc, out = orch.tmux_out(*said, ";", "capture-pane", "-p", "-t", pane, ";", *said,
                            socket=orch.seat_socket(session), rows=True)
    first, *rows = out.split("\n")
    read = re.fullmatch(r"<cursor ([01]) ([0-9]+) ([0-9]+) ([0-9]+) ([0-9]+)>", first)
    if rc or not read or rows[-1:] != [first]:
        return None
    try:
        row, height, column, width = map(int, read.groups()[1:])
    except ValueError:
        return None
    # tmux reports cursor_x == pane_width while a wrap is pending.
    if not (row < height == len(rows) - 1 and width > 0 and column <= width):
        return None
    return rows[:-1], read[1] == "1", row, column


def off_composer(session, *, confirm=None):
    """Is that seat's terminal cursor outside its composer's box, of a harness keeping it there
    while keys go there (`[screen] cursor`): one opening a dialog moves it into the dialog, and
    a key sent then goes into the dialog's search, Enter picking one of its rows.  The box is
    the bottom run of rows its `composer` pattern names, read with the cursor (`pane_cursor`);
    a dialog drawn inside that box itself, in a pane too short for it to clear the box, is not
    told apart.  A cursor or pane that cannot be read is outside, and so is a hidden cursor,
    which shows no field taking keys, wherever it stands.  So is every key while a side chat shows
    (`side_chat`): whichever chat has them, a line for the seat is not for that one.
    That newer capture must also pass `confirm` where an Enter depends on the visible draft."""
    try:
        harness = seat_model(config.load(), session["name"])[0]
        chrome = screen(harness) if harness else {}
    except (config.Error, OSError):
        return False
    if chrome.get("side"):
        pane = pane_text(session)
        if side_chat(harness, pane) or not pane.strip() or confirm and not confirm(pane):
            return True
    if not chrome.get("cursor") or not chrome["composer"]:
        return False
    rows, shown, at, _ = pane_cursor(session) or ([], False, 0, 0)
    box = [chrome["composer"].fullmatch(row.strip()) is not None for row in rows]
    if not shown or True not in box:
        return True
    top = bottom = max(row for row, inside in enumerate(box) if inside)
    while top and box[top - 1]:
        top -= 1
    return not top <= at <= bottom


def _send_enter(session, log, *, confirm=None):
    """One Enter completing a line already begun, its moment kept for `_unprompted`; False where
    the send failed or the seat's cursor is off its composer (`off_composer`)."""
    name = session["name"]
    if off_composer(session, confirm=confirm):
        return False
    rc, out = orch.tmux_out("send-keys", "-t", _pane(session), "Enter",
                            socket=orch.seat_socket(session))
    if rc != 0:
        log(f"WARN could not type into the {name} seat: {out[-200:]}")
        return False
    seat_write(name, entered_at=time.time())
    return True


def _send_line(session, text, log, typed=lambda: None, *, source="ak", put=None,
               receipt_fields=None, aside=None):
    """Type one literal line; the caller waits KEY_GAP before sending its Enter.

    `typed` is told the moment the text is in, before the Enter that can still fail.
    `source="owner"` marks an owner's reply relayed unchanged, including from Discord, "move" a
    line that moves the seat's model.
    None means unread input, a cursor off the composer (`off_composer`), `aside` over it yet or, for ak's own line,
    the owner's pause deferred it before any receipt or key was written.
    `put`, where given, puts the text in in place of its keys, and says whether it did.
    `receipt_fields`, where given, adds caller metadata to the input receipt before typing, so
    it survives a failed `typed` callback.
    """
    name = session["name"]
    record = config.session_records().get(name, {})
    # The owner, 17 Dec 2026, of the seats they paused: "let them finish their work, btu then not
    # continue".  Every line ak typed into them began another turn; a move's begins none.
    if pane_unread(session) or source == "ak" and config.paused(name):
        return None
    plugin = orch.seat_plugin(record)
    if aside and not _put_away(session, plugin.name, aside) or off_composer(session):
        return None
    sent = plugin.receipt(record, plugin.conversation(record, record.get("cwd")), text, source)
    if receipt_fields:
        sent = {**receipt_fields, **sent}
    # A restart between text and Enter must still know whose line is in the composer.
    with input_receipt(name, sent) as retract:
        rc, out = (orch.tmux_out("send-keys", "-t", _pane(session), "-l", text,
                                 socket=orch.seat_socket(session)) if put is None
                   else (0, "") if put() else (1, "its editor did not put the line in"))
        if rc != 0:
            retract()
            log(f"WARN could not type into the {name} seat: {out[-200:]}")
            return False
    typed()
    return True


def kept_asked_first(session, harness=None, held=True):
    """Before a key goes into that seat: a line or an Enter sent where its turn has ended
    opens a new one, so a question it kept back for that end is asked first, on a look of
    the typer's own, and what the typer reads next is the question as it always stood.
    `held` says the caller holds the seat's typing lock, which is the notice's own."""
    name = session["name"]
    if not seat_read(name).get("unasked"):
        return
    try:
        harness = harness or seat_model(config.load(), name)[0]
        if harness:
            ask_kept_back(name, harness, live_state(session, harness), held=held)
    except (config.Error, OSError):
        pass


def _beside(harness, pane):
    """The manifest's `[aside]` where that pane shows its answer, in the composer's place."""
    aside = config.manifest(harness).get("aside")
    hints = " ".join(re.split(r"\n\s*\n", strip_sgr(pane).rstrip())[-1].split())
    return aside if aside and re.match(aside["shown"], hints) else None


def _put_away(seat, harness, aside):
    """Whether the answer in that composer's place (`_beside`) is closed for a line now: only one
    whose owner gave no key for as long as past text of theirs (`_past_text`)."""
    with suppress(OSError):
        if (where := seat_editor(seat)) and time.time() - os.stat(where["tty"]).st_atime >= DRAFT_STILL:
            orch.tmux_out("send-keys", "-t", where["id"], aside["away"], socket=orch.seat_socket(seat))
            return _wait_ready(lambda _: composer_draft(harness, pane_text(seat)) == "", None)
    return False


def type_checked(session, text, log, harness=None, guard=nullcontext,
                 veto=lambda name: False, typed=lambda: None, pending=False, *, source="ak",
                 entered=lambda lines: None, receipt_fields=None, prepare=None,
                 unfit=lambda pane: False):
    """Type one line with a gap before Enter, and confirm it left the composer's line.

    Delivery is at least once: no mark, receipt or transcript read closes every crash window
    between the Enter and the queue rewrite, so nothing that types through this promises
    exactly once.

    Text, a KEY_GAP pause, then Enter; within SENT_WAIT the typed text, and each line joined
    with it, has to be gone from the bottom region and the whole composer (`_wait_sent`). A
    working seat can still hold unsent text. A dialog counts as landed, never as a reason for
    another Enter.  If still held, wait once more, retrying Enter first only if both ttys
    appear drained.  Still held after that, log and return False, leaving the composer alone.
    `guard` covers text, gap and first Enter, with `veto` read once before typing, so
    another sender cannot join the line and a later veto cannot strand it. Confirmation
    waits release the guard; a retry Enter checks the veto under it again. `typed` is
    told the moment the text is in the composer, `entered` each time tmux takes its Enter, with
    the lines the composer held at the check that Enter went on (`composer_lines`);
    `prepare`, when given, prepares before the final `veto` and literal send and yields its
    `typed` callback.
    `pending` sends only its locked Enter.
    The owner can type in the seat: each Enter goes only while the locked read
    (`composer_lines` or the whole frame) shows the line -- whitespace never compared, and
    whole where the line is `pending`: no key of this call is proof it is ak's -- and the
    first waits up to SENT_WAIT for that, once more for a visibly unfinished line or one
    whose keys are still unread (`_wait_framed`). Read as anything else, the line gets no Enter and
    stays in the composer with what joined it, none of it removed, and this answers False as
    for any line not sent: only a later pass that knows the line sends it (`finish_own_lines`),
    and any other is the owner's to send or delete.
    None means the line was deferred before its text went in: keys its terminal has not read
    yet, a composer `composer_draft` does not read empty, a seat whose harness has no
    composer to read, or a screen `unfit` refuses, asked of that same last capture.
    """
    text = terminal_mod.keyed(text)    # a typed escape or newline is a key, not text
    try:
        seat = dict(session, name=config.resolve_session(session["name"]))
    except (config.Error, OSError):
        seat = dict(session)
    seat = _harness_session(seat)
    name = seat["name"]
    if harness is None:
        try:
            harness, _ = seat_model(config.load(), name)
        except (config.Error, OSError):
            harness = None

    lines = None        # what the composer held at the check an Enter goes on
    last = ""
    framed = confirm = None
    undrawn = True      # no poll has read anything but an empty composer

    def alone(held):
        nonlocal lines, last, undrawn
        last = pane_text(seat)
        if confirm:
            return held == who and confirm(last)
        lines = composer_lines(held, seat, text, exact=pending, harness=harness, pane=last)
        undrawn = undrawn and _reads_undrawn(last, harness, lines)
        return bool(lines)

    with guard() as held:
        who = held if held is not None else name
        with (nullcontext() if pending else prepare or nullcontext(typed)) as publish:
            kept_asked_first(seat, harness, held=held is not None)
            if veto(who):
                return False
            # New text goes only into a composer read empty under the guard, as the owner types
            # while another sender holds it: typed onto the owner's text, read whole or in part,
            # its Enter sends both; under a dialog it answers it; where no composer shows it
            # runs as a command.  A line left pending was read in its composer, whatever chrome
            # is drawn around it.
            if not pending:
                pane = pane_text(seat)
                if harness is None or composer_draft(harness, pane) != "" and (
                        not _beside(harness, pane) or asking(who, harness, pane)) or unfit(pane):
                    return None
                sent = _send_line(seat, text, log, publish, source=source,
                                  receipt_fields=receipt_fields, aside=_beside(harness, pane))
                if not sent:
                    return sent
        if not pending:
            time.sleep(KEY_GAP)
        if not _wait_ready(alone, who):
            framed = None if pending else harness_load(harness)._hook("framed_draft")
            confirm = framed and _wait_framed(seat, who, harness, last, text, framed, undrawn)
            if not confirm:
                return _no_enter(who, text, log)
            lines = [text]
        if not _send_enter(seat, log, confirm=confirm):
            return False
        entered(lines)
    if _wait_sent(seat, harness, lines, framed):
        return True
    if not pane_unread(seat):
        with guard() as held:
            if (veto(held if held is not None else name)
                    or not alone(held if held is not None else name)):
                return False
            if not _send_enter(seat, log, confirm=confirm):
                return False
            entered(lines)
    if _wait_sent(seat, harness, lines, framed):
        return True
    log(f"WARN {name}: typed text sits unsent in its composer: {_shown(text)}")
    return False


def type_into(session, text, log, stale=lambda held: False, *, source="ak", asked=False):
    """One line and Enter into a seat, the way the inbox is asked its question.

    `stale` is asked beside the owner's question, under the same lock and with the name the
    seat goes by now, so what changed while the pane was read or the lock waited still counts.
    `asked` types it past an open question too: the line goes on with a turn it never stopped.
    None goes in before a relaunch's own (`relaunch_first`).
    Queued on the seat's main conversation where its server takes lines (`_offer_main`), None not yet.
    """
    refused = lambda held: (not asked and holds_typing(held)
                            or stale(held) or relaunch_first(held, text))
    plugin, thread = _main_route(session["name"], None)
    if thread is not False:
        return _offer_main(session, {"line": terminal_mod.keyed(text)}, None, refused, None) or None
    return type_checked(session, refused_too(plugin, session["name"], text, None), log, None,
                        guard=lambda: notify.session_lock(session["name"]),
                        veto=refused, source=source)


def title_record(name, record=None):
    """Under the seat lock, retire title sends when its recorded conversation changes."""
    if record is None:
        record = config.session_records().get(name, {})
    conversation = record.get("conversation")
    if record.get("title_conversation", conversation) != conversation:
        # Retiring sends does not invalidate the title already recorded by a launch or receipt.
        config.update_session(name, title_sync=None, title_superseded=None,
                              title_conversation=conversation)
        record = config.session_records().get(name, {})
    return record


def follow_title(session, log=lambda _: None):
    """An owner's custom title names the seat; one its harness gave in its place does not."""
    if any(session.get(key) for key in orch.CLOSED):
        return None
    with notify.session_lock(session["name"]) as name:
        record = config.session_records().get(name, {})
        plugin = orch.seat_plugin(record)
        restores = getattr(plugin.module, "title_restores", None)
        record = title_record(name, record)
        title = plugin.session_title(record)
    if (not title or title in (name, record.get("session_title")) or
            title in record.get("title_superseded", []) or
            restores and restores(record, title)):
        return None
    aliases = {old for old, target in config.session_aliases().items() if target == name}
    aliases -= orch.held_names()
    new = orch.unique_name(title, orch.taken_names() - {name} - aliases)
    if not new:
        return None
    if new == name:
        # The owner may have changed only case or punctuation. The seat is now named,
        # and the title still needs its normalized spelling even if we sent it before.
        if record.get("unnamed"):
            orch.rename(name, name, log=log)
        if record.get("session_title") == name:
            sync_title(dict(session, name=name), log, force=True)
        return None
    new = orch.rename(name, new, log=log)
    log(f"{name}: renamed from the conversation title to {new}")
    return new


def composer_draft(harness, pane):
    """The composer's whole text without whitespace, "" when empty, None where none is found."""
    rows = _composer_rows(harness, pane)
    return None if rows is None else re.sub(r"\s+", "", "".join(rows))


def _composer_rows(harness, pane, *, exact=False, _whole=True):
    """The rows of text in the composer, [] when empty, None where none is found.

    Read on any turn, from its prompt row down to the chrome under it: a wrap or a newline
    puts text on the rows below.  Found the way the draft rule finds it: where the harness
    rules its composer only a prompt row that rule closes is one -- a user's status line under
    the rule never is, whatever its mark.  Two chats side by side have a composer each: the rows
    of both, None where either is not found.
    """
    if chats := _side_by_side(harness, pane):
        own, side = (_composer_rows(harness, chat, exact=exact) for chat in chats)
        return None if own is None or side is None else own + side
    chrome = screen(harness)
    pane = _boxed(pane) if chrome["boxed"] else pane
    if (shaded := _shaded_composer(chrome, pane)) is not None:
        parts, whole, closed = shaded
        return parts if whole and (closed or not exact) else None
    found, cropped = _read_composer_rows(chrome, pane, exact=exact, full=False)
    if found is not None or not (exact and _whole and cropped and not chrome["scrolls"]):
        return found
    # Exact reads whose field's top sits above `PANE_LINES` fall back to every row of the capture:
    # a refused prompt a `restores_prompt` harness puts back into its field can grow past
    # `PANE_LINES`, and cropping there read it as `None` and held the seat on its spent login
    # although the pane showed all of it.  Measured 8 Dec 2026 on installed ak 12f219020 with a
    # real 2.4.6 harness in a sealed box, two logins, the first refusing for its free limit, 13
    # runs: prompts up to 8 rows moved the seat every time (login parked 3.0 to 6.6 s after
    # refusal, relaunched at 6.6 to 13.2 s); a 13-row prompt shown whole in a 50-row pane never
    # did (no relaunch, login unparked, later tick unchanged); the field grew to 16 text rows in
    # 50 rows and 13 in 40.  The owner, 19 Nov 2026: "Obvisouly the account should switch if
    # another has usage remaining. This should happen as fast as possible."; 7 Dec 2026: "Build
    # the switch".  A harness that scrolls its box without a mark (`scrolls`) stays on the tail.
    return _read_composer_rows(chrome, pane, exact=exact, full=True)[0]


def _read_composer_rows(chrome, pane, *, exact=False, full=False):
    raws, rows = _screen_rows(pane if full else pane_tail(pane))
    if chrome["draft"]:
        # A composer no prompt mark finds: its manifest finds the framed block it holds,
        # and finding none reads as empty -- where the composer itself is on the
        # screen, a row its pattern names; with none there, a blank capture above all, nothing
        # was read.  Its rows are read as drawn, the tail's blank rows among them: their inset
        # tells its prompt row from text, and a blank row ends a box, so an older one framed
        # above it is none of it while a bare row inside it can be a draft's own.  Faint or
        # muted text (`[screen] faint`) inside the block is blanked as a placeholder, while
        # the frame itself stays plain so a grey rule still bounds the composer.
        raw_all = pane.splitlines()
        drawn = [strip_sgr(row).rstrip() for row in raw_all]
        top = [at for at, row in enumerate(drawn) if row.strip()][-PANE_LINES:]
        tail_start = top[0] if top else len(drawn)
        start = 0 if full else tail_start
        source = "\n".join(drawn[start:])
        found = list(chrome["draft"].finditer(source))
        if full:
            tail_at = len("\n".join(drawn[:tail_start])) if tail_start else 0
            below = chrome["footer"] and re.compile(chrome["footer"].pattern.removesuffix("$"), re.I)
            found = [match for match in found if match.start() < tail_at < match.end()
                     and all(not (chrome["composer"] and chrome["composer"].fullmatch(row))
                             and (FOOTER.fullmatch(row) or below and below.search(row))
                             for row in (r.strip() for r in source[match.end():].split("\n")[1:]) if row)][-1:]
        if exact and not found:
            return None, True
        if not found and not (chrome["composer"]
                              and any(chrome["composer"].fullmatch(row) for row in rows)):
            return None, False
        bright = "\n".join(row[:len(plain)] for row, plain in zip(
            _bright_drawn(raw_all, chrome["faint"])[start:], drawn[start:]))
        parts = []
        for match in found:
            edge = match.groupdict().get("edge") or ""
            before = source[:match.start()].splitlines()
            plain_rows = [row[len(edge):].strip() for row in match["text"].splitlines()]
            # A block read without its opening is the end of one cropped above the read, a
            # padding row inside a draft is not its opening edge, nor is an edge at the start
            # of a cropped read proof that none of the draft sits above it.  A scroll marker
            # painted faint (`[screen] faint`) still proves the draft is cropped before blanking.
            if exact and (not match.groupdict().get("opening")
                          or chrome["scrolled"] is not None
                          and any(chrome["scrolled"].search(row) for row in plain_rows)
                          or edge and (
                              before and before[-1].startswith(edge)
                              or not before and len(_content_rows(pane)) > PANE_LINES)):
                return None, True
            text = bright[match.start("text"):match.end("text")]
            parts.extend(row[len(edge):].strip() for row in text.splitlines())
        return _unscrolled(chrome, parts, exact=exact), False

    def end(at):
        return next((row for row in range(at + 1, len(rows)) if chrome_line(chrome, rows[row])),
                    len(rows))

    marked = prompt_rows(raws)
    if exact:
        marked = [row for row in marked
                  if re.match(rf"(?:\s*│\s?)?[{PROMPT}]", strip_sgr(raws[row]))]
    at = next(iter(marked), None)
    stop = None if at is None else end(at)
    if exact and at is not None:
        # Key hints can also be owner text. Read through them to the last composer chrome
        # (its status or box edge), or an unindented closing rule before that chrome.
        stop = next((row for row in range(len(rows) - 1, at, -1)
                     if chrome["composer"] and chrome["composer"].fullmatch(rows[row])), None)
        if stop is not None:
            stop = next((row for row in range(at + 1, stop)
                         if re.fullmatch(RULE, strip_sgr(raws[row]).rstrip())), stop)
    if chrome["ruled"]:
        # Its box between its own rules; a pane's bottom row stands in where none is drawn.
        at, stop = ruled_composer(chrome, raws)
        if not exact and at is None and marked and marked[0] + 1 == len(rows):
            at, stop = marked[0], len(rows)
    # A box opened on its scrolled top rule shows only its last rows: never read whole, nor
    # read empty, however blank those rows.
    scrolled = at is not None and _scrolled_top(chrome, raws[at])
    if at is None or exact and (stop is None or full and stop < len(rows) - PANE_LINES or scrolled
                               or any(dim_rows(raws, chrome["faint"])[at:stop])
                               or chrome["composer"] and chrome["composer"].fullmatch(rows[at])):
        return None, at is None
    parts = _unscrolled(chrome, _composer_parts(chrome, raws, rows, at, stop), exact=exact)
    return (None if scrolled and not parts else parts), False


def _unscrolled(chrome, rows, *, exact=False):
    """Those composer rows without what the harness draws on a composer scrolled past its
    height (`[screen] scrolled`: a scrollbar, a count of the rows above), none left empty."""
    if chrome["scrolled"] is not None:
        if exact and any(chrome["scrolled"].search(row) for row in rows):
            return None
        rows = [chrome["scrolled"].sub("", row) for row in rows]
    return [row for row in rows if row.strip()]


def _cropped_composer_rows(harness, pane):
    """The rows showing of a composer not read whole.  A shaded one's are on its block; any
    other's top is above the read: every row over its bottom chrome is its text, read inside a
    box's edges and without scroll marks, as rows under its prompt are."""
    chrome = screen(harness)
    if (shaded := _shaded_composer(chrome, pane)) is not None:
        return shaded[0]
    tail = content_lines(harness, pane_tail(_boxed(pane) if chrome["boxed"] else pane))
    return _unscrolled(chrome, [_inside_box(row) for row in tail])


def composer_holds(*args, **kwargs):
    """What `composer_lines` reads, in a word: "line", "empty" or "other"."""
    lines = composer_lines(*args, **kwargs)
    return "other" if lines is None else "line" if lines else "empty"


def composer_lines(name, session, line, cfg=None, *, exact=False, end=False, harness=None, pane=None,
                   owner=True):
    """What that seat's composer holds now, off one capture: "line", as the lines it is, `line`
    alone or all of those joined with it; "empty", as none; or "other", as None --
    anything else, nothing read, or a question to the owner on the screen, as a dialog that
    keeps the composer drawn is.

    "line" is that line and nothing else, as its composer shows it: all of it; its end, rows
    of it, where it is taller than the composer shows -- one composer scrolls to its last rows,
    and another's top goes above the read; or the harness's fold of a line longer than `[screen]
    folds_over`.  What the owner types goes in at its end, so none of these is a line with the
    owner's words beside it, and a one-row draft that only ends the way the line does is the
    owner's.  Spaces alone beside the line read as the line: a wrap draws as whitespace too, so
    none of it is told apart, and the owner took that on 15 Nov 2026, as nothing with content
    is lost and a cursor is drawn differently by every harness.  It is also a composer read whole holding that line joined in order with others
    ak typed there (`_joined`): a line drawn late joins the next.
    `exact` requires the whole composer to be read and hold the full line: a cropped or
    scrolled composer, suffix or paste fold is no proof without a delivery mark; `end` takes
    its end there too (`_shows_end`), as a field shows a line taller than it without a mark.
    `harness`, given, is the one a caller read the seat as, and the composer is read as that one's.
    """
    try:
        name = config.resolve_session(name)
        harness = harness or seat_model(config.load() if cfg is None else cfg, name)[0]
    except (config.Error, OSError):
        return None
    pane = pane_text(session) if pane is None else pane
    if not harness or not pane.strip() or asking(name, harness, pane):
        return None
    rows = _composer_rows(harness, pane, exact=exact)
    if rows is not None and not re.sub(r"\s+", "", "".join(rows)):
        return []
    chrome = screen(harness)
    if not exact and rows is None and (_shaded_composer(chrome, pane) is not None
                                       or len(_content_rows(pane)) > PANE_LINES):
        rows = _cropped_composer_rows(harness, pane)
    held, whole = re.sub(r"\s+", "", "".join(rows or ())), re.sub(r"\s+", "", line)
    folded = (chrome["folded"] is not None and chrome["folds_over"] is not None
              and len(line) > chrome["folds_over"])
    # lines drawn joined and owner-receipt checks read a composer whole: owner text can sit above a crop
    read = held if exact else re.sub(r"\s+", "", "".join(_composer_rows(harness, pane, exact=True, _whole=False) or ()))
    if not owner and read and _joined(name, read, owner=False) is None:
        return None
    if held and (held == whole or (end or not exact) and _shows_end(rows, whole)
                 or not exact and folded and chrome["folded"].fullmatch(held)):
        return [line]
    lines = read and _joined(name, read, owner=owner) or ()
    return lines if whole in [re.sub(r"\s+", "", typed) for typed in lines] else None


def _shows_end(rows, whole):
    """Those composer rows are the end of a line taller than its composer shows, `whole` being
    the line without whitespace: rows of it, as `composer_holds` reads them, never one row."""
    return len(rows) > 1 and whole.endswith(re.sub(r"\s+", "", "".join(rows)))


def own_line(name, harness, session, pane=None, *, owner=True):
    """A line ak typed there that its composer, read whole, holds alone or joined (`_joined`),
    else None: ak's to send, never the owner's unsent text.  On 14 Nov 2026 a line its harness
    never took was back whole in a seat's composer after an idle compaction, eleven lines and a
    day after ak typed it."""
    held = re.sub(r"\s+", "", "".join(_composer_rows(harness, pane_text(session) if pane is None else pane, exact=True) or ()))
    return next(reversed(_joined(name, held, owner=owner) or ()), None) if held else None


def _joined(name, held, *, owner=True):
    """The lines ak typed one after another into that seat's current conversation that the
    composer text `held` is all of, whitespace aside, joined in order, else none: one of them,
    whichever, or several, as a harness that draws a line late joins it to the next one ak types
    there, and both are still ak's to send (22 Oct 2026).  One typed into a conversation the seat
    has left is no longer the seat's to be sent, and none is proven its own while its harness
    names no conversation: receipts of two launches that named none look alike.  Nor is one
    queued into the conversation directly, whose receipt holds its `message_id`: it never went
    through the composer, so a draft matching it is the owner's.  With `owner` false, a latest
    match touching an owner receipt returns None so no fixed line overrides it.  A latest match
    touching a job receipt whose job rejects it (`job.receipt_eligible`) makes the whole group
    ineligible."""
    seat = notify.conversation_of(name)
    if seat is None or (owner and not seat[3]):
        return None if seat is None and not owner else []
    plugin, conversation = seat[0], seat[3]
    receipts = [sent for sent in entries(config.seat_file("input", name))
                if sent.get("harness") == plugin.name and "message_id" not in sent
                and (plugin.went_into(sent) or None) == (conversation or None)]
    bare = [re.sub(r"\s+", "", str(sent.get("text"))) for sent in receipts]
    for end in range(len(bare), 0, -1):     # the latest first
        start = end
        while start and len("".join(bare[start:end])) < len(held):
            start -= 1
        if "".join(bare[start:end]) == held:
            group = receipts[start:end]
            if not owner and any(sent.get("source") == "owner" for sent in group):
                return None
            if not conversation:
                return []
            if any("job" in sent for sent in group):
                from . import job as jobs
                if not all(jobs.receipt_eligible(sent) for sent in group):
                    return []
            return [str(sent.get("text")) for sent in group]
    return []


def _composer_parts(chrome, raws, rows, at, stop):
    """What is typed in a composer from its prompt row `at` down to `stop`, a part a row, none
    empty: the draft rule and `composer_draft` both read it here.  Bright text only -- what is
    typed over the start of a suggestion is a draft, the rest of it drawn faint after it none --
    and a boxed composer's edges, chrome on every row of it, left out."""
    boxed = rows[at].startswith("│") and rows[at].endswith("│")
    bright = _bright_rows(raws, chrome["faint"])
    parts = [_draft_text(bright[at][:-1].rstrip() if boxed else bright[at], chrome["composer"])]
    for plain in bright[at + 1:stop]:
        parts.append(_inside_box(plain) if boxed else plain)
    return [part for part in parts if part]


def _inside_box(row):
    """A composer row inside its box's edges, where it is drawn in one."""
    return row[1:-1].strip() if row.startswith("│") and row.endswith("│") else row


def sync_title(session, log=lambda _: None, *, force=False):
    """Record a title only once the harness takes it; abandon a name after three tries."""
    if any(session.get(key) for key in orch.CLOSED):
        return False

    with notify.session_lock(session["name"]) as name:
        session = dict(session, name=name)
        record = title_record(name)
        plugin = orch.seat_plugin(record)
        synced = plugin.sync_title(name, record)
        if synced is not None:
            if synced:
                config.update_session(name, session_title=name, title_sync=None)
            return synced
        line = plugin.title_command(name)
        attempt = record.get("title_sync")
        tries = (attempt or {}).get("tries", 0) if (attempt or {}).get("name") == name else 0
        if not line:
            return False
        pending = (plugin.title_command(attempt["name"])
                   if attempt and attempt.get("tries") and attempt.get("pending", True) else None)
        if pending:
            session = _harness_session(session)
        composed = [True] if pending and composer_draft(
            plugin.name, pane_text(session)) == re.sub(r"\s+", "", pending) else []
        if composed:
            line = pending    # our line still needs Enter, even after its seat changes name
        title = plugin.session_title(record)
        # A harness whose own naming can replace an acknowledged name restores it: an
        # empty receipt means our name is absent again, so repair it with the same cap.
        restores = getattr(plugin.module, "title_restores", None)
        if (record.get("session_title") == name and not force and not tries and not composed
                and not (restores and restores(record, title))
                and title not in record.get("title_superseded", [])):
            return False
        if title == name and not composed:
            config.update_session(name, session_title=name, title_sync=None)
            return True
        if tries >= 3 and not composed:
            if not attempt.get("failed"):
                log(f"WARN {name}: title did not take after three tries; leaving it until its name changes")
                config.update_session(name, title_sync=dict(attempt, failed=True))
            return False

    session = _harness_session(session)

    def veto(held):
        # A rename or another sender may have won while we waited. The receipt and each
        # send share the seat's lock; only confirmation polls release it.
        current = config.session_records().get(held, {})
        if (held != name or current.get("title_sync") != attempt
                or current.get("conversation") != record.get("conversation")):
            return True
        pane = pane_text(session)
        state = _decided_state(name, plugin.name, pane)
        if holds_typing(name) or state in (None, "asking"):
            return True
        if not plugin.title_ready(current, state):
            return True
        if composed:
            return composer_draft(plugin.name, pane) != re.sub(r"\s+", "", line)
        if state not in ("at_prompt", "working"):
            return True
        return composer_draft(plugin.name, pane) != "" and not _beside(plugin.name, pane)

    def typed():
        nonlocal attempt
        composed.append(True)
        attempt = {"name": name, "tries": tries + 1, "pending": True}
        config.update_session(name, title_sync=attempt,
                              title_conversation=record.get("conversation"))

    sent = type_checked(session, line, log, plugin.name,
                        guard=lambda: notify.session_lock(name), veto=veto,
                        typed=typed, pending=bool(composed),
                        unfit=lambda pane: login_ended(name, plugin.name, pane))
    with notify.session_lock(name) as held:
        current = config.session_records().get(held, {})
        if (held != name or current.get("title_sync") != attempt
                or current.get("conversation") != record.get("conversation")):
            return False
        title = plugin.session_title(current)
        if (sent and line == plugin.title_command(name)
                and (title == name or title is None and plugin.title_facts["unreadable"])):
            config.update_session(name, session_title=name, title_sync=None)
            return True
        if sent:
            # Delivery ends ownership of the composer even while its title receipt waits.
            config.update_session(name, title_sync=(dict(attempt, pending=False)
                                  if attempt["name"] == name else None))
    return False


def at_prompt(session, cfg=None, pane=None):
    """Is that seat's harness sitting at its own prompt, waiting to be typed into?

    The tick's own test before it nudges a stalled seat, off one fresh capture: a line typed
    into a turn in flight lands in a composer nobody is reading, and the harness sends it
    whenever its turn happens to end -- or never.  A seat nobody is in has no prompt at all.

    Only positive evidence counts, and `classify` offers `at_prompt` as its answer when it has
    none: with no hook fact and no rule that matched it says so in `authority`, which is empty
    exactly then.  A blank capture, a screen no adapter can read, a harness between turns with
    its hooks not installed -- none of those is a seat waiting to be typed into, whichever
    harness owns the word, and the absence of a `working` signal is not the presence of a
    prompt.  `health` drops a blank capture before it gates anything and this drops it too.
    """
    if any(session.get(key) for key in orch.CLOSED):
        return False
    try:
        harness = seat_model(config.load() if cfg is None else cfg, session["name"])[0]
        if not harness:
            return False
        pane = pane_text(session) if pane is None else pane
        if not pane.strip():
            return False        # a failed or blank capture is no evidence that it is free
        found = live_state(session, harness, pane=pane, cfg=cfg)
    except (config.Error, OSError):
        return False
    return _free(harness, found)


def _free(harness, found):
    """Does that read put the seat at its prompt: a rule or hook saying so, no turn in flight."""
    if not found.get("authority") or found.get("screen_busy"):
        return False            # nothing said anything, or the screen still shows busy
    return found.get("state") == "at_prompt" and not _turn_in_flight(harness, found)[0]


def takes_line(session, cfg=None, pane=None, *, switch=False):
    """May a line be typed into that seat now: at its own prompt, or stopped on background work,
    whose composer stays open and sends a typed line at once (`background` on that hook event);
    a move's line (`switch`) also in a turn, of a harness that takes one there (`[switch]
    midturn`)."""
    if at_prompt(session, cfg=cfg, pane=pane):
        return True
    if any(session.get(key) for key in orch.CLOSED):
        return False
    try:
        harness = seat_model(config.load() if cfg is None else cfg, session["name"])[0]
        if not harness:
            return False
        pane = pane_text(session) if pane is None else pane
        if not pane.strip():
            return False
        found = live_state(session, harness, pane=pane, cfg=cfg)
        midturn = switch and (config.manifest(harness).get("switch") or {}).get("midturn") is True
    except (config.Error, OSError):
        return False
    return (found.get("hooked_event") in marked_events(harness, "background")
            or midturn and _turn_in_flight(harness, found)[0])


def quiet_prompt(session, held, cfg=None, *, switch=False):
    """May a new line go into that seat, the one its send lock calls `held`?

    One capture under that lock, right before the first key, says all of it: the seat at its
    prompt, no question up, and its composer read empty -- never onto the owner's draft, short
    or wrapped, a dialog, or a screen whose composer cannot be read.  A side chat's own say nothing
    of it: no key goes into a pane that draws one (`off_composer`).
    """
    pane = pane_text(session)
    try:
        harness = seat_model(config.load() if cfg is None else cfg, held)[0]
        if harness and side_chat(harness, pane):
            return takes_line(session, cfg=cfg, pane=pane, switch=switch)
    except (config.Error, OSError):
        return False
    return bool(harness and takes_line(session, cfg=cfg, pane=pane, switch=switch)
                and not asking(held, harness, pane)
                and (composer_draft(harness, pane) == "" or _beside(harness, pane)))


DRAFT_STILL = 120       # a seat whose terminal took no keys this long is not one the owner types in:
                        # only then is their text set aside for a line (`_past_text`)


def seat_editor(session, cfg=None):
    """{"id", "tty", "keys", "harness"} of that seat's pane, whose editor `_edit` asks a step: a
    seat its launch gave ak's, of a harness naming the keys that open it (`[screen] editor`), or
    None."""
    try:
        harness = seat_model(config.load() if cfg is None else cfg, session["name"])[0]
        keys = screen(harness)["editor"] if harness else ()
    except (config.Error, OSError):
        return None
    rc, out = (orch.tmux_out("display-message", "-p", "-t", _pane(session),
                             "#{pane_id}\t#{pane_pid}\t#{pane_tty}",
                             socket=orch.seat_socket(session)) if keys else (1, ""))
    pane, pid, tty = (out.split("\t") + ["", ""])[:3] if rc == 0 else ("", "", "")
    return ({"id": pane, "tty": tty, "keys": keys, "harness": harness}
            if pane.startswith("%") and aside_editor.launched(pid, tty) else None)


def _edit(session, where, mode, line=""):
    """Ask ak's editor for `line` or `back` with that line (`aside_editor`) and press the keys
    that open it: its answer, or None where it gives none within SENT_WAIT, or where no key
    goes out as the pane's cursor is off its composer (`off_composer`) or its composer, read
    just before them, may hold a paste the editor would lose (`_may_paste`).  The editor reads
    the composer itself, which a screen can draw late or cropped.  The keys go in one write, as
    a harness opening a new session can drop a first key typed alone, but each one typed into a
    menu only once the screen shows what the key before it drew (`[screen] editor_shows`):
    where the menu never opens, it would be the owner's.  The ask goes out with the last key, as
    the editor takes none asked longer ago than `aside_editor.FRESH`, the menus' waits included.
    It is taken back after, for the owner's own edit never to find -- one that keys went out for
    and that went unanswered turned to `none`, which an edit they open late leaves as it is."""
    bound = dict(session, pane=where["id"])
    if off_composer(bound) or _may_paste(where["harness"], bound):
        return None
    server, pane, ask = orch.seat_socket(session), where["id"], ""
    keys, shows = where["keys"], screen(where["harness"])["editor_shows"]
    split = len(keys) - len(shows)
    writes = [(None, keys[:split]), *((shown, (key,)) for shown, key in zip(shows, keys[split:]))]
    after = ("set-option", "-pu", "-t", pane, aside_editor.ASK)
    try:
        for at, (shown, chord) in enumerate(writes, 1):
            if shown and not _shows(bound, shown):
                return None
            if at == len(writes):
                ask = aside_editor.request(mode, line)
                if orch.tmux_out("set-option", "-p", "-t", pane, aside_editor.ASK,
                                 orch.tmux_literal(ask), socket=server)[0] != 0:
                    return None
            if orch.tmux_out("send-keys", "-t", pane, *chord, socket=server)[0] != 0:
                return None
        for _ in range(int(SENT_WAIT / SENT_POLL)):
            rc, said = orch.tmux_out("show-options", "-pqv", "-t", pane, aside_editor.ASK,
                                     socket=server)
            if rc == 0 and (word := aside_editor.answer(ask, said)):
                return word
            time.sleep(SENT_POLL)
        after = ("set-option", "-p", "-t", pane, aside_editor.ASK,
                 orch.tmux_literal(aside_editor.request("none")))
    finally:
        orch.tmux_out(*after, socket=server)
    return None


def _shows(session, shown):
    """Whether that seat's screen, read whole, shows `shown` within SENT_WAIT."""
    for _ in range(int(SENT_WAIT / SENT_POLL)):
        if shown.search(strip_sgr(pane_text(session))):
            return True
        time.sleep(SENT_POLL)
    return False


def _may_paste(harness, session):
    """Whether that seat's composer may hold a paste its harness's editor would lose or never
    takes (`[screen] pasted`): one it shows, or any draft not read whole, which may hold one
    above the rows it shows."""
    pasted = screen(harness)["pasted"]
    if pasted is None:
        return False
    pane = pane_text(session)
    if composer_draft(harness, pane) == "":
        return False
    rows = _composer_rows(harness, pane, exact=True)
    return rows is None or bool(pasted.search("\n".join(rows)))


def _editor_kept(session):
    """{pane: (state, line it put)} of each pane of that seat, and of the one `pinned` named
    wherever it has moved since, whose text ak's editor keeps (`aside_editor.pack`), or None
    where tmux cannot say.  The editor writes one only for a step asked under the seat's send
    lock, so one read under that lock holds whichever of them the owner selects meanwhile."""
    server = orch.seat_socket(session)
    rc, names = orch.tmux_out("list-buffers", "-F", "#{buffer_name}", socket=server)
    if rc != 0:
        return None
    if not any(name.startswith(aside_editor.kept("")) for name in names.split("\n")):
        return {}
    rc, panes = orch.tmux_out("list-panes", "-s", "-t", f"={session['name']}:", "-F",
                              "#{pane_id}", socket=server)
    if rc != 0:
        return None
    found = {}
    for pane in {*panes.split("\n"), session.get("pane")}:
        if pane and aside_editor.kept(pane) in names.split("\n"):
            rc, stored = orch.tmux_out("save-buffer", "-b", aside_editor.kept(pane), "-",
                                       socket=server)
            if rc != 0 or not stored:
                return None
            state, put, _ = aside_editor.unpack(stored.encode())
            found[pane] = (state, put.decode())
    return found


def _editor_read(session, where, cfg=None):
    """That seat's screen as (harness, pane, live state) where it may be asked an editor step
    now, or None: none of its pane's input unread (`where`, `seat_editor`), read with no
    question or picker up (`[[rule]] picker`) -- the step's keys open the editor from a composer
    alone, and a picker drawn on over what it puts there takes its Enter.  However recently its
    terminal took keys: text given back goes only into a composer empty or holding the line
    alone, and the terminal takes ak's own keys as it does the owner's."""
    name = session["name"]
    try:
        harness = seat_model(config.load() if cfg is None else cfg, name)[0]
        pane = pane_text(session) if harness else ""
        found = live_state(session, harness, pane=pane, cfg=cfg) if pane.strip() else {}
        picker = _picker_up(harness, found)
    except (config.Error, OSError):
        return None
    return ((harness, pane, found) if found.get("authority") and not found.get("screen_busy")
            and not asking(name, harness, pane) and not picker and not pane_unread(session) else None)


def _picker_up(harness, found):
    """Whether that seat's screen, read as `found` (`live_state`), shows a picker
    (`[[rule]] picker`), which may draw its composer empty above it."""
    return any(rule["picker"] and rule["id"] == found.get("rule")
               for rule in screen(harness)["rules"])


def drafts_back(cfg):
    """Each tick: text ak's editor set aside from a pane of a seat's (`aside_editor.ASIDE`) asked
    back, every read and key of the step on that pane, whichever the owner selects: the editor
    hands it back only into an empty composer, however the pass that put ak's line in its place
    ended.  A line still in the composer is the mark's pass to send first, and a line the seat
    is owed (a `midturn` mark no prompt has gone in since, as `continue_turns` reads it) goes
    before any text back.  Text a switch carried goes back sooner, by these same rules
    (`carried_back`); this pass gives back what that could not."""
    for session in orch.sessions():
        _draft_back(session, cfg)


def _draft_back(session, cfg):
    """`drafts_back`'s pass on that seat, where it is open: whether it still keeps text set aside
    after it, as far as tmux can say."""
    if (not session or session.get("legacy") or any(session.get(key) for key in orch.CLOSED)
            or not _editor_kept(session)):  # most keep nothing: no seat's send lock waited on
        return False
    with notify.session_lock(session["name"]):
        mark = seat_read(session["name"]).get("midturn")
        if mark and not prompted_since(session["name"], mark.get("at", math.inf)):
            return True     # its line goes first: text back in the composer would go with it
        aside = False
        for pane, (state, _) in sorted((_editor_kept(session) or {}).items()):
            bound = dict(session, pane=pane)
            where = state == aside_editor.ASIDE and seat_editor(bound, cfg)
            read = where and _editor_read(bound, where, cfg)
            aside |= state == aside_editor.ASIDE and not (
                read and composer_draft(read[0], read[1]) == ""
                and _edit(bound, where, "back") == "sent")
        return aside


CARRY_WAIT = 60     # how long text a switch carried waits for the harness launched to show its
                    # composer empty, before the tick's pass is what gives it back


def carried_back(name):
    """Text a switch carried (`carry_draft`) given back by `drafts_back`'s rules as soon as the
    harness launched in that seat shows its composer empty: tried each SENT_POLL for CARRY_WAIT,
    under the seat's lock, which the switch holds over its respawn and the line it marks."""
    for _ in range(int(CARRY_WAIT / SENT_POLL)):
        if not _draft_back(orch.find(name), None):
            return
        time.sleep(SENT_POLL)


def start_carried_back(name):
    """`carried_back` for that seat in a process of its own session, started unmarked, which
    marks itself: the switch returns at once, and the menu it came from ends none of
    it by ending.  The process, or None where none could start, which leaves the text to the
    tick's pass."""
    try:
        return subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
             "from agentkit import owner, watch; owner.mark('draft return'); "
             "watch.carried_back(sys.argv[2])",
             str(Path(__file__).resolve().parents[1]), name],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, env=owner.unmarked())
    except OSError:
        return None


def _past_text(session, cfg=None):
    """That seat's pane whose editor ak's line goes in through (`seat_editor`), or None: its turn
    over, its composer read holding text, or read empty with text that editor keeps, which it can
    draw late -- on the read its editor may be asked a step on too (`_editor_read`).  The owner:
    text they leave standing in a seat never keeps ak's line out of it (19 Oct 2026).  A composer
    not read whole -- a picker drawn in its place, text too tall for its rows, or scrolled past
    them -- says nothing it holds."""
    def past(harness, pane, found):
        return found and _composer_open(harness, found) and (
            _composer_rows(harness, pane, exact=True)       # rows of text, none left empty
            or composer_draft(harness, pane) == "" and _editor_kept(session))
    try:
        harness = seat_model(config.load() if cfg is None else cfg, session["name"])[0]
        pane = pane_text(session) if harness else ""
        found = live_state(session, harness, pane=pane, cfg=cfg) if pane.strip() else {}
    except (config.Error, OSError):
        return None
    where = past(harness, pane, found) and seat_editor(session, cfg)   # most seats ask no editor
    try:
        alone = where and time.time() - os.stat(where["tty"]).st_atime >= DRAFT_STILL
    except OSError:
        return None
    read = alone and _editor_read(session, where, cfg)
    return where if read and past(*read) else None


def _line_through(session, where, held, mark, log, receipt, cfg=None, *, source="ak",
                  receipt_fields=None):
    """Under the seat's send lock: the line in through ak's editor, which sets aside what else the
    composer holds (`aside_editor`), its Enter once the composer shows the line alone, and the
    text kept given back into the composer that Enter emptied, never into a question its turn
    put up there, whose own field the editor's keys open too.  `receipt` has the mark, with the
    pane, once the line is in; what is left undone is that mark's pass's (`_line_left`)."""
    text = mark["line"]
    if not _send_line(session, text, log, lambda: receipt(dict(mark, pane=where["id"])),
                      source=source, put=lambda: _edit(session, where, "line", text) == "line",
                      receipt_fields=receipt_fields):
        return False
    if not _wait_ready(lambda name: composer_holds(name, session, text, cfg) == "line", held):
        return _no_enter(held, text, log)
    _send_enter(session, log)
    return (_wait_ready(lambda name: composer_holds(name, session, text, cfg) == "empty", held)
            and _editor_read(session, where, cfg)
            and _edit(session, where, "back", text) == "sent" and not pane_unread(session))


def _line_left(session, text, log, cfg, stale, answered=None):
    """A mark's pass on a line ak's editor put in, on the pane it went into (`_line_through`):
    the line is that editor's to read, as the screen draws what it puts there late -- its Enter
    where it is still alone in the composer, and delivered once it has left, the text kept given
    back into the composer it left empty -- once its harness asks nothing about it (`_asks`)."""
    with notify.session_lock(session["name"]) as held:
        where = (not stale(held) and not (answered and _asks(session, held, text, log, cfg,
                                                             answered))
                 and seat_editor(session, cfg))
        word = where and _editor_read(session, where, cfg) and _edit(session, where, "back", text)
        if word == "unsent":
            kept_asked_first(dict(session, name=held))
            _send_enter(session, log)
        return word == "sent" and not pane_unread(session)


def carry_draft(session, harness, pane, to, cfg=None):
    """Whether the owner's unsent text in that seat's composer is kept from a switch ending its
    harness, on any turn: its composer read empty in `pane`, its screen just read, through
    `harness`, the one it runs or None (`orch.running_harness`); or lifted whole by
    ak's editor (its `line` step with no line) into its pane's kept buffer, which the respawn
    keeps with the pane, or left there, set aside already for a line of ak's -- and either way
    handed to the harness launched there next as soon as it shows its composer empty
    (`start_carried_back`).  Not where the editor gives no answer, or finds text typed since
    that set aside, which no step merges.  Only through ak's editor, which reads a composer
    whole, and only to a harness (`to`) that opens it too: a screen draws a draft late, wrapped
    and cropped, and elsewhere the text would go with the old harness.  Not where the editor may
    not be asked a step now either (`_editor_read`): a question or picker drawn since, or input
    unread, would take its keys.
    Under the seat's lock its caller holds over the respawn too, so nothing hands the text back
    to the harness going."""
    # nothing to keep in a composer read empty, but a picker may draw it empty over the owner's text
    if harness and composer_draft(harness, pane) == "" and not (
            pane.strip() and _picker_up(harness, live_state(session, harness, pane=pane, cfg=cfg))):
        return True
    where = screen(to).get("editor") and seat_editor(session, cfg)
    if not (where and _editor_read(session, where, cfg)
            and _edit(session, where, "line") in ("line", "unsent")):
        return False
    start_carried_back(session["name"])
    return True


def _mark(session, text):
    """The mark of `text` typed into that pinned seat (`pinned`): the seat's tmux birth, and its
    pane's process where tmux says it."""
    return {"line": text, "seat": session.get("created"),
            **({"pid": session["pid"]} if "pid" in session else {})}


def typed_line(session, typed):
    """The line keyboard mark `typed` still holds in that seat's live pane and process (`_mark`),
    or None once the seat or pane process has moved on."""
    if not (isinstance(typed, dict) and isinstance(typed.get("line"), str) and typed["line"]):
        return None
    text = typed["line"]
    if typed.get("pane"):
        there = pinned(dict(session, pane=typed["pane"]))
        return text if typed == dict(_mark(there, text), pane=typed["pane"]) else None
    return text if typed == _mark(pinned(session), text) else None


def _respawned(session, stale):
    """`stale`, or that pinned seat's pane (`pinned`) not running the process it was pinned
    with, by tmux's word, asked under the send lock: a launch holding the lock may respawn the
    pane while a pass waits for it, and the harness started there has none of the pass's line."""
    return lambda held: stale(held) or pinned(session) != session


def _asks(session, name, text, log, cfg, answered):
    """Whether that pinned seat's bottom rows, read once as drawn, end on what its harness asks
    before it takes a line of its `[switch]` (`asks`) -- a card above a composer is the
    transcript's.  Where they do, the keys that say yes (`yes`) go into its pane and `answered`
    is told, unless its terminal holds input unread, which the card would take first."""
    try:
        harness = seat_model(config.load() if cfg is None else cfg, name)[0]
        block = config.manifest(harness).get("switch") or {}
        asks = _pattern(block.get("asks") and f"(?:{block['asks']})\\Z",
                        f"adapters/{harness}.toml", re.M)
    except (config.Error, OSError):
        return False
    rows = "\n".join(strip_sgr(row).rstrip() for row in pane_tail(pane_text(session)).split("\n"))
    keys = [key for key in block.get("yes") or () if isinstance(key, str) and key]
    if not (asks and keys and asks.search(rows)):
        return False
    if not pane_unread(session) and orch.tmux_out(
            "send-keys", "-t", _pane(session), *keys, socket=orch.seat_socket(session))[0] == 0:
        answered()
        log(f"said yes to what {name} asked before it took {text}")
    return True


def _main_route(name, cfg):
    """(plugin, conversation) a line for that seat is queued on, read afresh in a pass too: False
    where its launch takes lines from its keyboard alone, None while nothing can say (`queues_on`)."""
    try:
        with look.aside():
            harness = seat_model(config.load() if cfg is None else cfg, name)[0]
            plugin, launched = harness_load(harness), config.resolved_record(name) or {}
            return plugin, plugin.queues_on(launched) if harness or not launched else None
    except (OSError, config.Error):
        return None, None


def _direct_mark(mark):
    """Whether `mark` is a whole direct-offer mark (`_offer_main`); a damaged one waits."""
    with suppress(OSError, config.Error):
        return (isinstance(mark, dict) and 0 < (_stamp(mark.get("at")) or 0) < math.inf
                and all(isinstance(mark.get(key), str) and mark[key].strip()
                        for key in ("harness", "conversation", "text", "message_id"))
                and bool(harness_load(mark["harness"])._hook("read_result_seen")))
    return False


def offer_arrived(name, mark, cfg=None, deadline=None, stale=lambda held: False):
    """What became of the line queued under that mark (`_offer_main`): True where a turn of its
    conversation has it, None while it may still come, and False once it never will: nothing there
    holds it, or the seat has left that conversation.  Only on False is it sent again.  One that
    stands in its queue, as after its owner's Escape, is begun (`start_queued`) while it may be."""
    if not _direct_mark(mark):
        return None
    # Given no deadline, the look and the start have one each: a turn of hours took the look 2 to 5.5 s (1 Jan 2027).
    there, until = mark["conversation"], lambda: deadline or time.monotonic() + SENT_WAIT
    try:
        arrived = harness_load(mark["harness"]).result_seen(
            name, there, mark["text"], mark["message_id"], deadline=until(), offered_at=mark["at"])
    except (OSError, config.Error):
        return None
    if arrived is None:
        with suppress(OSError, config.Error):   # a record gone or unread says nothing either way
            # a seat reopened on that conversation names it before its launch does (`queues_on`)
            kept = (config.resolved_record(name) or mark).get("conversation")
            if there != kept and _main_route(name, cfg)[1] not in (None, there):
                return False
            with notify.session_lock(name, wait=notify.holds_session(name)) as held, look.aside():
                if held and _main_route(held, cfg)[1] == there:     # held elsewhere: tried next pass
                    harness_load(mark["harness"]).start_queued(held, there, mark["text"], mark["message_id"], lambda: not (
                        stale(held) or relaunch_first(held, mark.get("line")) or config.paused(held)
                        or seat_closed_by_owner(held) or usage_out(held)
                        or hook_may_ask(held, mark["harness"]) or seat_read(held).get("unasked")), until())
    return arrived


def _offer_main(session, mark, receipt, stale, cfg):
    """Queue the line of that mark on the seat's main conversation: keys go to whichever chat its
    pane has open.  True once a turn there has it.  `receipt` keeps the mark before the line goes,
    and is handed None where it did not; without one no later pass looks for the line, so one look
    here begins it where it stands, and True unless it cannot have gone."""
    text, kept = mark["line"], False
    try:
        # with a receipt a seat held elsewhere is tried next pass; its caller can hold it itself
        waits = receipt is None or notify.holds_session(session["name"])
        with notify.session_lock(session["name"], wait=waits) as held, look.aside():
            plugin, thread = _main_route(held, cfg) if held else (None, None)
            if not thread:
                return False
            text = refused_too(plugin, held, text, cfg)
            mark |= {"harness": plugin.name, "conversation": thread, "text": text, "source": "ak",
                     "message_id": str(uuid.uuid4()), "at": time.time()}

            def allow():
                nonlocal kept
                kept = not (stale(held) or config.paused(held) or seat_closed_by_owner(held)
                            or hook_may_ask(held, plugin.name)
                            # a question kept back is a look's to ask first (`ask_kept_back`)
                            or receipt and (seat_read(held).get("unasked") or receipt(mark) is False))
                return kept

            receipt or kept_asked_first(dict(session, name=held), plugin.name)
            offer = plugin.queue_result
            if text != CONTINUE_LINE and text == keystroke(plugin.name, text):
                offer, text = plugin.continue_main, CONTINUE_LINE   # to its server a command is words
            deadline = time.monotonic() + SENT_WAIT     # the offer's and the look's after it
            if offer(held, thread, text, mark["message_id"], allow, deadline=deadline) == "unsent":
                if kept and receipt:
                    receipt(None)
                return False
            if receipt is None:
                # Its owner's Escape left it standing there (1 Jan 2027); `continue_main` begins its own.
                # Still under this lock: a look that finds it taken leaves the line to a next pass.
                if offer == plugin.queue_result:
                    offer_arrived(held, mark, cfg, stale=stale)
                return True
    except (OSError, config.Error):
        return False
    return _wait_ready(lambda name: offer_arrived(name, mark, cfg, deadline, stale) is True, held)


def type_at_prompt(session, text, log, cfg=None, typed=None, receipt=None, *,
                   source="ak", stale=lambda held: False, answered=None, switch=False,
                   entered=None, unseen=None, receipt_fields=None, prepare=None):
    """One line into a seat, and only while its harness sits at its own prompt -- a move's line
    (`switch`) in a turn too, where its harness takes one there (`takes_line`).

    The prompt is tested twice: once here, and once more inside the send lock, because two
    runs ending together would both find the seat free and the second would then type into
    the turn the first had just started; and inside the lock, off that one capture, a composer
    that is not read empty -- holding any text, under a dialog, or unreadable -- gets no keys.  Only the first send is gated that way -- past it
    the line is already in the composer, and the seat working is what sending it did.

    A line goes into a composer once: a second copy is read twice, whether the first was taken
    or still waits for its Enter.  `receipt` is handed a mark the moment the text is in, for the
    ending's own record to keep until its delivery is recorded; given that mark back as `typed`,
    this only presses Enter, and only while the composer still holds the line alone, as it has
    for SENT_WAIT -- read under the send lock, past any dialog -- and once that composer, read
    whole, is empty and the terminal reports no unread input, the seat has it.  `entered` is told
    each time tmux takes an Enter a pass sent the line read alone, the first pass's too; given
    `unseen`, the time the line went in where no such Enter of its caller's nor yes (`answered`)
    is kept for the mark, that empty composer says nothing, as a harness that has read the line
    can draw it late, until UNSEEN_FOR after it: by then an Enter not the caller's took it, or
    it was lost, and it is typed again, as a first pass types it.  With a `receipt` and no `entered`
    that time is the line's own receipt's (`_unprompted`).  A composer holding anything else, or
    one that cannot be read, says nothing yet: a line wrapped past the bottom rows still sits
    there.  Given `answered`, a `switch` line (`orch.switch_lines`) its harness asks about in
    the composer's place, however it went in, is first answered yes off that capture (`_asks`),
    `answered` told so that its caller gives it no more for that mark: a harness that has read
    the yes can draw its composer back after the next pass reads the card, and a second yes
    would land there.  The next pass reads the composer back; the owner's own move, with no
    such line, is theirs to answer.  The mark names the seat by its tmux birth, in whole seconds and kept by a pane
    respawned in place, and the pane's process (`pinned`): a harness started since, its
    composer empty, runs under another and matches no mark, so the line is typed again; one
    that lives on keeps it.  A mark naming no process, from before marks named one, matches
    no seat whose process tmux says.  `stale` is asked under the send lock
    too, with the name the seat goes by then, before each key and a mark's confirmation: a line
    that has stopped being this seat's to have, or a pane whose process changed since its pin
    (`_respawned`), is typed no further.  So is any but a move's before a relaunch's own
    (`relaunch_first`), one typed already aside.  Every Enter, the first, its retry and a mark's,
    goes only while the composer holds the line alone (`composer_holds`, `type_checked`).  The
    line is delivered only once its composer reads empty with no unread terminal input, the
    first pass's as a mark's: one the owner edited while its Enter was confirmed no longer
    reads whole there, and is still theirs to send.
    For literal keys, `prepare(mark)` can stage the receipt under the send lock before the
    final prompt check and yield the callback that publishes it in place of `receipt` once the
    text is in.
    Text left standing in a seat launched with ak's editor holds none of it back: the line goes
    in through that editor, which sets the text aside and gives it back (`_past_text`), and a
    mark naming the pane it went into is that editor's to read (`_line_left`).
    No line goes in as keys while ak's editor keeps text of any pane of the seat's, which its
    composer can draw late, nor where tmux cannot say whether it does (`_editor_kept`).  Every
    read and key of a pass goes to the pane the seat showed as it began (`pinned`): a composer
    read empty is the one typed into, whichever pane the owner selects meanwhile.  A
    question the seat asked with
    `ak notify needs` holds none of this back: the seat works on what does not wait on the
    answer, which only the owner's own prompt gives (`notify.progress`).  A line `too_long`
    refuses is never typed, only logged; one typed before that still gets its Enter.
    With a `receipt`, a seat whose harness's server takes lines gets no key but a move's (`_offer_main`).
    A line typed may ask for a refused turn too (`refused_too`): its mark holds it as typed, and
    `text` is taken either way.
    """
    # as `type_checked` types it: marks match
    text = line = terminal_mod.keyed(text).removesuffix(REFUSED_TOO)
    if isinstance(typed, dict) and "message_id" in typed:
        arrived = offer_arrived(session["name"], typed, cfg, stale=stale)
        if arrived is None:
            return False
        if arrived and typed["line"] == text or not arrived and receipt is None:
            return True     # an earlier line's arrival tells nothing of this one
    if isinstance(typed, dict) and typed.get("line") == line + REFUSED_TOO:
        text = typed["line"]
    if isinstance(typed, dict) and typed.get("pane"):
        # ak's editor's line is in the pane its mark names, whichever the owner selects since:
        # it is that pane's process the mark names
        there = pinned(dict(session, pane=typed["pane"]))
        if typed == dict(_mark(there, text), pane=typed["pane"]):
            return _line_left(there, text, log, cfg, _respawned(there, stale), answered)
    session = pinned(session)
    stale = _respawned(session, stale)
    if typed == _mark(session, text):
        with notify.session_lock(session["name"]) as held:
            # another pass's Enter, sent outside this lock, can be drawn late: as that pass's own
            # retry (`type_checked`), one more goes only to a line still there SENT_WAIT on
            _wait_ready(lambda name: composer_holds(name, session, text, cfg) != "line", held)
            if stale(held) or answered and _asks(session, held, text, log, cfg, answered):
                return False    # the screen is somebody else's, or asks first: next pass
            holds = composer_holds(held, session, text, cfg)
            if holds == "line":
                kept_asked_first(dict(session, name=held))
                if _send_enter(session, log) and entered:
                    entered()
            if holds != "empty" or pane_unread(session):
                return False    # the next pass reads whether that Enter sent it
            # measured on 9 Dec 2026 at a prompt after a refused turn: the harness read a line's
            # keys within 5-70 ms yet drew its composer empty for 100-240 ms at 100x30, past
            # 0.5-1 s on narrower or busy panes, and once over 8 s: before its Enter, an empty
            # composer can still draw the line
            if receipt and not entered:
                unseen = _unprompted(held, text)
            if unseen is None:
                return True
            if clock("AK_OWED_CLOCK") - unseen < UNSEEN_FOR:
                return False
        # an Enter not the caller's took it, or it was lost: typed again, as a first pass types it
    text, overtaken = line, stale
    # a move's line begins no turn, so it waits for no relaunch's and for no pause's end
    source = "move" if switch else source

    def stale(held):
        return overtaken(held) or not switch and relaunch_first(held, line)

    if not switch and usage_out(session["name"]):
        # the seat moves to a model that has usage for a line owed it (`restart_elsewhere`), as for
        # a turn cut off (`continue`), but none was: it is told of no cut
        with seat_lock(session["name"]):
            live = seat_read(session["name"])
            if live.get("usage_wait"):
                _seat_put(session["name"], live,
                          {"usage_wait": {**live["usage_wait"], "owed": True}})
        return False
    refusal = too_long(text)
    if refusal:     # its builder's fault: a folded line reads as the owner's paste
        log(f"WARN {text[:60]}… not typed into {session['name']}: {refusal}")
        return False
    plugin, thread = (None, False) if switch else _main_route(session["name"], cfg)
    if receipt and thread is not False:
        return _offer_main(session, _mark(session, text), receipt, stale, cfg)
    receipt = receipt or (lambda mark: None)
    where = _past_text(session, cfg)
    if not where and not takes_line(session, cfg=cfg, switch=switch):
        return False
    if plugin:      # read at its prompt, so past the end of its last turn
        text = refused_too(plugin, session["name"], line, cfg)
        if too_long(text):
            return False    # no room to ask for the refused turn: that one goes on first (`health`)
    mark = _mark(session, text)
    if where:
        with notify.session_lock(session["name"]) as held:
            if stale(held) or _past_text(session, cfg) != where:
                return False
            kept_asked_first(dict(session, name=held))
            return _line_through(dict(session, name=held), where, held, mark, log, receipt, cfg,
                                 source=source, receipt_fields=receipt_fields)
    composed = []

    def veto(held):
        if stale(held):
            return True
        if composed:
            return False        # the text is typed; what is left is the Enter that sends it
        composed.append(True)
        # text ak's editor keeps, or gave back, can be drawn late: only that editor reads it
        return not quiet_prompt(session, held, cfg, switch=switch) or _editor_kept(session) != {}

    return (type_checked(session, text, log, None,
                         guard=lambda: notify.session_lock(session["name"]), veto=veto,
                         typed=lambda: receipt(mark), source=source,
                         entered=lambda _lines: entered and entered(),
                         receipt_fields=receipt_fields, prepare=prepare(mark) if prepare else None)
            and composer_holds(session["name"], session, text, cfg) == "empty"
            and not pane_unread(session))


def usage_out(name):
    """Whether a turn begun in that seat now would be refused: its usage is out until a moment yet to
    come, not one `seat_account` guessed, which it guesses anew as each passes; or its login ended,
    which no moment brings back.  A line for it waits for its usage, or for its move to a model that
    has some."""
    waiting = seat_read(name).get("usage_wait")
    if not isinstance(waiting, dict):
        return False
    if waiting.get("signed_out"):
        return True
    until = _stamp(waiting.get("until"))
    return until is not None and until > time.time() and not waiting.get("guessed")


def holds_line(name):
    """What keeps a line from that open seat's chat, by its last look, as `ak run status` says it."""
    if config.paused(name):
        return "its session is paused"
    if usage_out(name):
        return "its session is out of usage"
    found = seat_read(name)
    if found.get("state") == "asking":
        return "its chat has a question open"
    if not _composer_open(orch.seat_harness(config.resolved_record(name) or {}), found):
        return "its chat is in a turn"      # its hook's turn too, under a composer drawn open
    thread = _main_route(name, None)[1]
    if thread is None:
        return "its chat cannot be reached yet"
    if thread is False and found.get("state") == "draft":   # a server takes a line past any text (`_offer_main`)
        return "its chat holds unsent text"
    if relaunch_first(name, None):
        return "its chat goes on with its cut-off turn first"
    if thread and found.get("unasked"):     # a typed line asks it on its way (`kept_asked_first`)
        return "its chat has a question to ask first"
    return "until its chat is free"


def untyped(session, cfg=None):
    """What a look at that seat reads when no line went into it -- its state, what decided it, and
    its composer -- and whether it read at its prompt.  One read at its prompt that took no line
    contradicts itself, so its screen is kept (`refused-<seat>.txt`) for the cause to be read off
    it."""
    if config.paused(session["name"]):
        return "the owner paused it", False
    if usage_out(session["name"]):
        return "its usage is out", False
    try:
        harness = seat_model(config.load() if cfg is None else cfg, session["name"])[0]
        pane = pane_text(session) if harness else ""
        found = live_state(session, harness, pane=pane, cfg=cfg) if pane.strip() else {}
    except (config.Error, OSError):
        found = {}
    if not found:
        return "its screen could not be read", False
    draft = composer_draft(harness, pane)
    # a turn its hook began goes on under a composer drawn empty, where the harness's spinner no
    # longer says what its working rule reads: that is no seat at its prompt
    turn = found.get("hooked") == "working" and found.get("state") != "working"
    said = (f"it reads {found.get('state')} by {found.get('rule') or 'nothing'}"
            + (f", its {found.get('hooked_event')} hook says its turn runs" if turn else "")
            + ", its composer "
            + ("empty" if draft == "" else "not found" if draft is None else "holding text"))
    if not _free(harness, found):
        return said, False
    try:
        path = config.seat_file("refused", session["name"])
        path.write_text(pane)
    except (OSError, config.Error):
        return said, True
    return f"{said}; its screen is kept in {path}", True


# --- a seat whose process died under its runs ------------------------------
# The seat comes back by itself, the way its number in the menu opens it, and is told what
# it missed: handback.announce does it for a run that finished under a gone seat, and the tick
# for a seat that dies while a run of its is still going.  The owner hears only when that
# fails, and never about a seat they ended themselves.

FRESH_NOTE = ("; this seat was started fresh because its earlier conversation could not be "
              "resumed")
HANDBACK_MAX_AGE = 3600   # an ending older than this when first seen is history, never replayed
ORPHAN_GRACE = 600        # a gone seat is reopened only when the run ended while it was alive
                          # or within ten minutes of its death
PREEXISTING_NOTE = "pre-existing ending; not replayed"
OWNER_CLOSED_REASON = "session closed by the owner"


def seat_stopped_at(name):
    """When the owner stopped that seat (`orch.cmd_stop`, `orch.mark_owner_closed`), or None:
    the mark in its state file, which a launch under the name clears again."""
    return seat_read(name).get("stopped_at") or None


def seat_ended_by_owner(name):
    """Whether that seat's harness ended on purpose: once back, it is owed nothing it was doing."""
    return bool(seat_stopped_at(name) or seat_closed_by_owner(name))


def seat_closed(name):
    """Whether that seat stays gone: `ak orch stop` ended it, or nothing of it is left.

    The stop writes `stopped_at` into the seat's state file, and a launch under the name
    clears it again.  A seat with neither a pane nor a record was stopped, forgotten or never
    agentkit's to open: there is nothing to bring back.
    """
    if seat_stopped_at(name):
        return True
    return not orch.find(name) and not config.session_records().get(name)


def seat_gone(name):
    """Whether nothing is left of that seat to tell: neither a pane nor a record.  A record ak
    cannot read proves nothing."""
    try:
        return not orch.find(name) and config.followed_session(name)[1] is None
    except config.Error:
        return False


def seat_closed_by_owner(name):
    """Whether the owner ended that seat on purpose: the menu's `stop`, `ak orch stop` or a pause script.

    The mark lives beside `stopped_at` in the seat's state file, which the stop writes and a
    launch under the name clears again.  A hand-back for such a seat waits for the owner to
    reopen it; it never reopens the seat itself.
    """
    try:
        return bool(seat_read(name).get("closed_by_owner") or seat_stopped_at(name))
    except (OSError, ValueError):
        return False


def ending_at(state):
    """When that run ended, or None where no ending date can be read."""
    for key in ("finished_at", "interrupted_at"):
        value = state.get(key)
        if run_record.finite_number(value):
            return float(value)
    return None


def is_preexisting(state, now=None):
    """Whether that ending is history the tick must never replay.

    An ending that finished before the hand-back existed, or more than an hour before the tick
    first sees it without a mark, is not delivered: it is marked `handed_back` with the note,
    and nothing is typed or reopened for it.  An error on the retry ladder belongs to the tick
    until its day is up (`error_since`), so its hour starts no earlier than then.  A record
    with no date to age by is delivered: an interruption has no ending date by nature, and
    history always has one.
    """
    at = time.time() if now is None else now
    ended = ending_at(state)
    if ended is None:
        started = state.get("started_at")
        return run_record.finite_number(started) and at - float(started) > HANDBACK_MAX_AGE
    since = state.get("error_since") if state.get("state") == "error" else None
    if run_record.finite_number(since):
        ended = max(ended, float(since) + 86400)
    return at - ended > HANDBACK_MAX_AGE


def seat_died_at(name):
    """When that seat's process went, or None where nothing says.

    The retention stamp writes `exited_since` when it first sees the seat exited; where tmux
    holds no seat at all -- the orphan path's normal state, a reboot or a killed server -- the
    record's `seen` is the death proxy, as `orch.sweep` reads it.  Unknown means recent: only a
    known death older than the grace keeps a seat closed.
    """
    try:
        record = config.session_records().get(name) or {}
        died = record.get("exited_since")
        if isinstance(died, (int, float)) and not isinstance(died, bool):
            return float(died)
        if not orch.find(name):
            seen = record.get("seen")
            if isinstance(seen, (int, float)) and not isinstance(seen, bool):
                return float(seen)
    except (config.Error, OSError, ValueError):
        pass
    return None


def orphan_fresh(state, name, now=None):
    """Whether that run or job ended while the seat was alive or within ten minutes of its death.

    Only then is the orphan path a reopening: a run that ended long after its seat went is not
    brought back to life for it.  A death nothing recorded is no reason to keep it closed.
    """
    ended = ending_at(state)
    if ended is None:
        started = state.get("started_at")
        if not run_record.finite_number(started):
            return False
        ended = float(started)
    died = seat_died_at(name)
    if died is None:
        return True
    return ended <= died + ORPHAN_GRACE


def sweep_preexisting(log, now=None):
    """Mark every unheard ending older than an hour as handed back, without replaying it.

    The first tick after the upgrade meets every historical ending unmarked, and a host whose
    tick was off for hours meets the endings it missed the same way: only endings younger than
    an hour are delivered when it comes back, and the older ones are marked here, in one log
    line with the count.  Nothing is typed and nothing is reopened.  An ending already seen --
    waiting for a closed or busy seat -- is not history and
    is left alone.  Only a candidate takes the delivery lock, and re-verifies under it with the
    mark so nothing lands between them; every other directory costs one unlocked read.
    """
    at = time.time() if now is None else now
    try:
        dirs = run_record.run_dirs()
    except OSError:
        return 0
    marked = []
    for run_dir in dirs:
        try:
            state = run_record.read_state(run_dir, reuse=True)
        except (OSError, ValueError):
            continue
        if not state or not handback.owes_ending(state):
            continue
        if state.get("handback_pending"):
            continue
        if not is_preexisting(state, at):
            continue
        try:
            with handback.delivery_lock(run_dir):
                # `mark_delivery` updates its caller's record. The fallback may be shared.
                current = run_record.read_state(run_dir) or dict(state)
                if not handback.owes_ending(current):
                    continue
                if current.get("handback_pending"):
                    continue
                if not is_preexisting(current, at):
                    continue
                if handback.mark_delivery(run_dir, current, handed_back=at,
                                         handback_note=PREEXISTING_NOTE,
                                         handback_pending=None):
                    marked.append(run_dir.name)
        except (OSError, ValueError):
            continue
    if marked:
        names = ", ".join(sorted(marked))
        log(f"marked {len(marked)} pre-existing endings as handed back "
            f"without replaying ({PREEXISTING_NOTE}): {names}")
    return len(marked)


def tell_gone(kind, state, directory, name, line, log, busy=None, *, prepare, waits):
    """Who hears of the end of that run or job (`kind`) where nobody is in `name`: `orchestrator`,
    reopened and told `line` as `prepare` fits it to its composer; `nobody`, nothing left of the
    seat; or None while the end waits, for the why `waits` writes (`handback_wait_reason`).  Never
    reopened: owner-closed, long gone, or history; a wait naming it reopens it (`wait_over`).  A
    failure is tried once a pass (`busy`).  The end's and the seat's locks are held.  A line queued
    on its conversation is owed under its mark to be looked for first; one in a composer went with it."""
    from . import job as jobs  # here, not at the top: it reaches watch
    typed = state.get("handback_typed") if jobs._direct(state.get("handback_typed")) else None
    if typed is not None:
        if not _direct_mark(typed):
            return None
        line = typed["line"]
    gone = f"the orchestrator session {name} this {kind} was launched from is gone"
    tried = {} if busy is None else busy.setdefault(None, {})
    pending, waited, why = state.get("handback_pending"), state.get("handback_wait_reason"), None
    if seat_closed_by_owner(name):
        why = OWNER_CLOSED_REASON
    elif seat_gone(name):
        log(f"{gone} with nothing left to reopen: {directory.name} is told to nobody")
        return "nobody"
    elif not pending and is_preexisting(state):
        return None
    elif ((kind == "job" or state.get("state") in run_record.ENDED) and waited_on(
            name, *handback._wait_facts(state, directory)) or not orphan_fresh(state, name)):
        pass
    elif name in tried:
        why = tried[name]
    else:
        if not waited:
            log(f"{gone}; reopening it")
        failed = revive(name, line, log, prepare=prepare, typed=typed)
        if failed is None:
            log(f"reopened {name} and asked it to continue {directory.name}")
            return "orchestrator"
        why = f"it could not be reopened: {failed}"
        tried[name] = why
    # Already waiting for the same is left alone: no rewrite and no second line every tick.
    if not pending or waited != why:
        waits(why)
        if why:
            log(f"{kind} {directory.name} waits for the {name} seat ({why})")
    return None


def revive(name, line, log, cfg=None, *, prepare, typed=None):
    """Bring a gone seat back on its own conversation, and owe it one line, or none.

    The way its number in the menu opens it: the saved conversation where the record holds
    one, and fresh where it does not -- then the line says so.  The line, once `prepare` fits it
    to its composer, is from then on ak's to deliver (`tell_owed`): tried once a seat just
    started has had INBOX_WARMUP, as the inbox is, and on every tick after until it is in,
    however long the harness takes to draw its prompt.  The answer is None when the seat came
    back, else why it did not, in a clause the owner's notice can end with.
    """
    try:
        back = orch.ensure(config.load() if cfg is None else cfg, name, log, saved=True)
    except (config.Error, OSError) as exc:
        return str(exc)
    if not line:
        return None
    if back == "fresh":
        line = line.removesuffix(FRESH_NOTE) + FRESH_NOTE
    name = config.resolve_session(name)
    owe_line(name, None, {"line": prepare(line), **({"typed": typed} if typed else {})})
    if back:
        time.sleep(INBOX_WARMUP)     # the TUI has to be listening before it is typed into
    with suppress(config.Error, OSError):   # owed already: a caller told otherwise tells it twice
        tell_owed(name, log, cfg)
    return None


def owe_line(name, was, *owed, wait=True, **fields):
    """The line owed to that seat as read, `was`, becomes the lines `owed`, in one write: added
    where `was` is None, a move's (`switch`) ahead of all but those begun or of an earlier move,
    and gone where none is given; nothing where `was` is owed no more.  Each added takes an id,
    so a teller late to retire the line it told never retires a later one with the same text.
    `fields` go into the seat's record in that same write, so both land or neither does.
    True where it wrote, False where `was` was owed no more or, without `wait`, its record is busy.
    Under the seat's send lock, which a rename takes too: written where the seat's record is."""
    with notify.session_lock(name) as held, seat_lock(held, wait) as locked:
        if not locked:
            return False
        data = seat_read(held)
        lines = list(data.get("owed_lines") or [])
        if was is None:
            for line in owed:
                line = {**line, "id": os.urandom(8).hex()}
                lines.insert(next((at for at, old in enumerate(lines)
                                   if not (old.get("switch") or old.get("typed"))), len(lines))
                             if line.get("switch") else len(lines), line)
        elif was in lines:
            at = lines.index(was)
            lines[at:at + 1] = owed
        else:
            return False
        _seat_put(held, data, {**fields, "owed_lines": lines or None})
        return True


def tell_owed(name, log, cfg=None):
    """The oldest line owed to that seat goes in at its quiet prompt (`type_at_prompt`),
    never onto text the owner typed there; the tick asks this of every seat, so the line waits
    for a harness however slow to draw its prompt.  Its mark is kept from try to try until the
    composer reads empty, so it goes in once.  `revive` in a run's process and the tick may both
    get here: each key goes only while the line it read still heads the seat's lines, read under
    the send lock, so a teller another one overtook types nothing more.  A line goes to the pane
    it names, a move's to its harness's, and a move's begins no turn: the next goes in at the
    same prompt, its harness's answers counted from the moment it went in (`switched`); what
    its harness asks before it takes it is answered once for each mark (`answered`).  The line
    keeps when it went in (`typed_at`), and for its mark the Enter a pass gave it (`entered`)
    and that yes: with neither, its composer read empty tells nothing (`unseen`).  A mark kept
    before ak kept that time is judged as one given its Enter."""
    owed = (seat_read(name).get("owed_lines") or [None])[0]
    seat = orch.find(name) if owed else None
    if not seat:
        return
    seat = dict(seat, pane=owed.get("pane"))
    line, read, typed = owed["line"], [owed], owed.get("typed")

    def kept(mark):
        # a typing starts the line again, an earlier one's Enter and yes gone with it: a mark
        # can come back, a pane's process unread for a pass, and would take them as its own
        rest = {key: value for key, value in owed.items() if key not in ("entered", "answered")}
        was, read[0] = read[0], {**rest, "typed": mark, "typed_at": clock("AK_OWED_CLOCK")}
        return owe_line(name, was, read[0], wait="message_id" not in (mark or {}))

    def keep(field):
        was, read[0] = read[0], {**read[0], field: read[0]["typed"]}
        owe_line(name, was, read[0])

    def overtaken(held):
        return (seat_read(held).get("owed_lines") or [None])[0] != read[0]

    asks = owed.get("switch") and owed.get("answered") != typed
    seen = typed in (owed.get("entered"), owed.get("answered"))
    if type_at_prompt(seat, line, log, cfg=cfg, typed=typed, receipt=kept, stale=overtaken,
                      answered=(lambda: keep("answered")) if asks else None,
                      switch=bool(owed.get("switch")), entered=lambda: keep("entered"),
                      unseen=None if seen else owed.get("typed_at")):
        fields = {"switched": time.time()} if owed.get("switch") else {}
        if owe_line(name, read[0], **fields):
            log(f"told {name}: {line}")
            if owed.get("switch"):
                tell_owed(name, log, cfg)


def tell_moves(name, log, cfg=None):
    """`tell_owed`'s passes for that seat, SENT_POLL apart, while it is owed a move's line
    (`switch`): one types the line, the next answers what its harness asks in its composer's
    place, the next reads that composer back and types the next line, so a move is in within
    seconds.  Over once its lines stand as they were for MOVE_STANDS: a harness slower than
    that, or busy in a turn that takes no move (`takes_line`), has its lines from the look its
    next event starts (`hook_look`), or the tick.  One pass where none is owed."""
    last = stood = None
    while True:
        tell_owed(name, log, cfg)
        with notify.session_lock(name) as name:     # its name now: a rename takes its lines along
            lines = seat_read(name).get("owed_lines") or []
        if lines != last:
            last, stood = lines, time.monotonic()
        if (not any(owed.get("switch") for owed in lines)
                or time.monotonic() - stood >= MOVE_STANDS):
            return
        time.sleep(SENT_POLL)


def move_behind(name):
    """`tell_moves` for that seat in a process of its own session, as a look goes
    (`start_look`), saying what it did in the tick's log (`note`): a move owes its lines and goes
    on, so no menu waits for a harness to redraw, and seats moved together move side by side.
    It marks itself.  Where it cannot start, the tick types the lines."""
    try:
        subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
             "from agentkit import owner, watch; owner.mark('seat move'); "
             "watch.tell_moves(sys.argv[2], watch.note)",
             str(Path(__file__).resolve().parents[1]), name],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, env=owner.unmarked(config.owner_env()))
    except OSError:
        pass


def seat_subscription(cfg, provider, record):
    """The subscription of that provider the seat of that record is on, or None where it lists
    none."""
    if not config.accounts(cfg, provider):
        return None
    return record.get("account") or config.DEFAULT_ACCOUNT


def window_ends(cfg, provider, name):
    """When the spent window of the subscription that seat is on resets, or None when nothing
    says it is spent.  Its own: another subscription's room or deadline says nothing of it."""
    account = seat_subscription(cfg, provider, config.session_records().get(name) or {})
    try:
        prov = usage.collect(cfg).get(provider) or {}
    except config.Error:
        return None
    if account is not None:
        prov = (prov.get("accounts") or {}).get(account) or {}
    ends = [meter.get("resets_at") for meter in prov.get("meters") or []
            if meter.get("exhausted") and isinstance(meter.get("resets_at"), (int, float))]
    return max(ends, default=None)


def stop_nudge(session, harness, pane, notice, records, dry_run, log):
    """The end-of-turn rule at a seat's prompt: a turn ends with a question asked through
    `ak notify needs`, a finished plan or a run or live job to wait on, and a seat that stopped on none
    of the three is told to get on with it.  A question mark on the screen asks nobody anything.
    An unnamed seat is told to name itself instead (`config.name_owed`), one whose turn reached
    the live host with no open line in its plan to write that down (`stop.live_unrecorded`), and
    one with a done plan whose project's suite reports no tests to fix it (`stop.untested`).

    A harness whose hook judges its stops is here only for a seat whose plan owes a line: a stop
    its hook never saw, as a reopened conversation has, or let stand on a reason since gone, as a
    run going that has merged.  What else the rule holds a seat to stays that hook's, and so does
    the turn a line ak still has to type it opens (`news_owed`).

    An unanswered question of this seat's own keeps it stopped once its closing message holds
    it, one left out sent the Stop hook's reminder (`questions.unseen`). Otherwise the decision
    reads the plan and the runs and jobs.

    A run of its own parked and undecided holds the stop past a run going, an `ak wait` and a
    plan that owes nothing, as it holds the hook's.  A wait that is over is wait_over's to end, with
    the line saying what ended it: a bare keystroke typed first would take
    the prompt that line waits for, and leave the seat deciding without it.

    Every `continue` is a new turn, so the hook's two blocks a turn cannot be counted here: a
    seat is nudged at most PARKED_NUDGES times for the same parked run, and the next stop
    stands, as the hook's third does.  A run keeps its count when it is resumed and parks again,
    so runs taking turns buy no more; only a newer notice for the seat, answered or not, starts
    every count again.

    The episode is `stop_episode`'s, read from stop_marks' marks, so a footer that repainted is
    the same episode.  A seat with no turn marked at
    all has ended none where anything could see it -- it is sitting at the prompt its harness
    opened on, showing a banner and not an answer -- and, owing nothing, the rule has nothing to
    hold it to, as the hook has nothing to judge a stop by before the first prompt of a session.

    A composer typed into and cleared again begins no turn and ends none, so neither mark
    moves for it: the seat is at its prompt with the same words it finished on, and what the
    user did in the meantime is their business.

    Completion needs no stall timer. Nothing is typed on this pass's capture alone: the seat
    is read once more first, because a composer the user has begun typing into is theirs and
    a line appended to it would send what they are still writing. Errors remain with the
    health pass's recovery. One completion look at a time, including the tick's fallback.

    A turn the owner stopped (`interrupted`) is no stop at all: no hook runs on an Esc, and the
    seat rests until their next prompt (owner, 14 Oct 2026).
    """
    if dry_run:
        return _stop_nudge(session, harness, pane, notice, records, dry_run, log)
    # A reply of the owner's answers a question first, the tick's typed-answer pass being later.
    # Answering takes `state_lock` (`forget`), which `orch.rename` takes before the seat's lock,
    # so it runs before either is held.  The seat's lock goes before `announcing`, as `orch` takes
    # both, and the typing below (`type_into`) holds it on.
    notify.answer_written(config.resolve_session(session["name"]))
    with notify.session_lock(session["name"]) as name, announcing(name):
        if name != session["name"]:
            # renamed since its caller read it: the pane and screen it was handed may be
            # another seat's by now, so the next look, under the new name, judges the stop
            return
        return _stop_nudge(dict(session, name=name), harness, pane, notice, records, dry_run, log)


def stop_episode(harness, began, said):
    """What one going back answers for.  Where no hook judges a stop, the turn and the words it
    stopped on: the same words after another turn are a new stop.  Where one does, the words
    alone: a `continue` that left them as they were was refused and is not typed again, and any
    real turn is that hook's to judge."""
    return [began, said] if stop_enforced(harness) else said


def stop_answered(harness, marks, said, side):
    """Whether ak sent that seat back for this stop already: for the words it `said`, beside a side chat for its hooks' last report."""
    sent, told = marks.get("stop_nudged"), marks.get("stop_nudged_at")      # 0: no report since the launch; None: an older ak's
    at = (marks.get("hooked_at") or 0) if screen(harness)["side"] else None     # it counts beside none too: one can have closed
    same = (not side or told is None) and sent == stop_episode(harness, _stamp(marks.get("turn_began")), said)
    return sent is not None and (same or told == at and bool(side or at or not sent))


def _stop_nudge(session, harness, pane, notice, records, dry_run, log):
    from . import stop
    name = session["name"]
    live = seat_read(name)
    if (live.get("state") != "at_prompt" or live.get("screen_busy") or live.get("interrupted")
            or records is None or live.get("closed_by_owner")
            or any(session.get(key) for key in orch.CLOSED) or session.get("legacy")):
        return          # a failed pass over run.json is no evidence that nothing is running
    owing = stop.owed(name)
    if not stop_enforced(harness) and (not owing or news_owed(name, own_runs(name, records))):
        return
    side = side_chat(harness, pane)
    if not side and _stamp(live.get("stop_said_at")) is None:
        return
    tail = pane_tail(pane)
    if (auth_expired_on(harness, tail, name) or stuck_on(harness, tail, name)
            or stall_mark(harness, pane, name, lambda _: None)
            or (load_state()["stalls"].get(name) or {}).get("told")):
        return
    began = _stamp(live.get("turn_began"))
    said = live.get("stop_said") or "" if side else progress_output(harness, tail)
    if not (side or said) or stop_answered(harness, live, said, side):
        return
    answers = {"stop_nudged": stop_episode(harness, began, said), "stop_nudged_at": live.get("hooked_at") or 0}
    # a question left out of the chat goes back, past one standing and with no turn watched to
    # its end
    unseen = questions.unseen(name, harness, live)
    if began is None and not unseen and not owing:
        return          # nothing has watched this seat finish a turn; there is none to judge
    if not unseen and owner_question(notice):
        return
    question = bool(unseen or notice and notice.get("kind") == "needs"
                    and (_stamp(notice.get("time")) or 0) >= (began or 0))
    wait = live.get("wait")
    if not question and isinstance(wait, dict) and wait.get("over") and not wait.get("told"):
        return      # its wait is over: wait_over says so, and why, before any continue
    ends, undecided = stop.recorded_ending(name, records, question=question)
    unrecorded = ends and not question and (stop.live_unrecorded(name)
                                            or stop.untested(name, records))
    if ends and not unrecorded and not unseen:
        return
    parked = [directory.name for directory, _ in undecided]
    nudged = {}
    if parked:
        since = (notify.last(name, include_seen=True) or {}).get("time")
        kept = live.get("parked_nudged")
        if isinstance(kept, dict) and kept.get("notice") == since and isinstance(
                kept.get("runs"), dict):
            nudged = kept["runs"]
        if all(nudged.get(run, 0) >= PARKED_NUDGES for run in parked):
            # it has had its nudges for every run parked: this stop stands, as `goes_back` reads
            if not dry_run:
                seat_write(name, **answers)
            return
        nudged = {"notice": since,
                  "runs": {**nudged, **{run: nudged.get(run, 0) + 1 for run in parked}}}
    keys = unseen or config.name_owed(name) or unrecorded
    if not keys:
        # A side chat hides the goal. Even in main, a resume hint can mean the owner paused it.
        keys = keystroke(harness, "/goal" if side else tail)
        if keys != CONTINUE_LINE and orch.harness_plugin(harness).goal_stopped(config.session_record(name) or {}):
            keys = CONTINUE_LINE
    why = ("left its question out of the chat" if unseen
           else "stopped with work open, no question and no run")
    if dry_run:
        log(f"would resume {name}, {why}, with {keys!r}")
        return
    current = pane_text(session)
    # A prompt hook can precede the composer redraw: the turn must be over too.
    found = observed(name, harness, current, live, time.time()) if current.strip() else {}
    if (not _free(harness, found) or found.get("interrupted") or found["side"] != side
            or (found.get("hooked_at") != live.get("hooked_at") if side
                else progress_output(harness, pane_tail(current)) != said)):
        return          # it moved, or the seat is the user's again: neither is this rule's
    if type_into(session, keys, log, asked=bool(unseen)):
        seat_write(name, **answers, **({"parked_nudged": nudged} if nudged else {}))
        log(f"{name}: {why}; typed {keys!r}")
        return True


class LoginMove:
    """Answer this launch's copy cards, then restore the seat's title and interrupted turn."""

    def __init__(self, session, harness, line, began):
        name = session["name"]
        self.harness = harness
        self.session = pinned(session)
        self.stale = _respawned(self.session, lambda held: held != name or prompted_since(held, began))
        menu = config.manifest(harness)["login_move"]
        self.cards, self.cursor = list(menu["cards"]), menu["cursor"]
        self.previous = self.login = self.last = None
        self.lines = [s for s in (orch.harness_plugin(harness).title_command(name), line) if s]

    def advance(self):
        """Read and act under the seat's send lock. True waits for another redraw."""
        with notify.session_lock(self.session["name"]) as held:
            if not self.session.get("pid") or self.stale(held):
                return False
            return self._answer(pane_text(self.session))

    def _answer(self, pane):
        rule, _ = screen_rule(self.harness, pane)
        if not rule or rule["id"] == self.previous:
            return True     # the next screen has yet to draw
        if self.cards and rule["id"] == self.cards[0]["id"]:
            region = pane_tail(strip_sgr(pane)).splitlines()[-rule["lines"]:]
            card = rule["rows"].search("\n".join(region))
            if not card or self.login and self.login != card["login"]:
                return False
            want = self.cards[0]["choose"].format(login=card["login"])
            rows = [r.strip() for r in card["options"].splitlines()]
            selected = [i for i, row in enumerate(rows) if row.startswith(self.cursor)]
            choices = [i for i, row in enumerate(rows)
                       if row.removeprefix(self.cursor).strip() == want]
            if len(selected) != 1 or len(choices) != 1:
                # A card without its copy row (an organization's policy can forbid the copy)
                # is left as drawn: the seat waits at it on this login and reads needs you.
                # The owner, 12 Dec 2026, asked whether ak should move such a seat back to
                # its first login by itself: "Good enough"; no login of theirs draws that card.
                return False
            if card[0] == self.last or pane_unread(self.session):
                return True
            delta = choices[0] - selected[0]
            key = "Down" if delta > 0 else "Up" if delta < 0 else "Enter"
            if orch.tmux_out("send-keys", "-t", _pane(self.session), key,
                             socket=orch.seat_socket(self.session))[0]:
                return False
            self.last, self.login = card[0], card["login"]
            if key == "Enter":
                self.previous = self.cards.pop(0)["id"]
            return True
        if not self.cards and self.lines and rule["state"] == "at_prompt":
            entered = []
            if type_at_prompt(self.session, self.lines[0], note, stale=self.stale,
                              entered=lambda: entered.append(True)) or entered:
                self.lines.pop(0)
            return bool(self.lines)
        return not self.cards and rule["state"] in ("working", "draft")


def _resume_on(cfg, name, log, account, continuing, still=None, model=None, home=False):
    """Resume that seat's conversation on `account` (and `model`, where moving to one it
    continues with), told what the move cut (`cut_off`), as its first prompt where its harness
    takes one (`orch.takes_line`), else typed after."""
    at, line = time.time(), cut_off(cfg, name, bool(continuing))[1]
    harness = seat_model(cfg, name)[0]
    takes = orch.takes_line(harness)
    resumed = orch.resume(cfg, name, log=log, hand_over=False, account=account, model=model,
                          still=still, line=line if takes else None, home=home,
                          continuing=bool(continuing or line))
    if line and resumed == "resumed":
        relaunched(name, harness, line, at, account=True, launched=takes)


def field_clear(harness, pane, last_prompt=None):
    """Whether the field is empty or holds only the prompt the handover keeps, read whole."""
    # The owner, 5 Nov 2026: "the text in the input field should never be deleted ... Have the
    # change happen as soon as the input field is empty again, then we never risk that the
    # input gets lost."  A screen's rules can read a tall draft as an empty prompt.
    if login_chooser(harness, pane):
        return True
    rule = last_prompt and screen_rule(harness, pane)[0]
    if rule and (rule["picker"] or rule["state"] == "asking"):
        return False    # a picker can hide a draft
    if composer_draft(harness, pane) == "":
        return True
    rows = last_prompt and _composer_rows(harness, pane, exact=True)
    return bool(rows and re.sub(r"\s+", "", "".join(rows))
                == re.sub(r"\s+", "", last_prompt() or ""))


def nothing_to_lose(seat, harness, last_prompt=None):
    """A respawn's last look at that seat's pane, its keys frozen (`orch.launch`'s `still`): its
    field empty or holding only the prompt handed over, and no keys its terminals hold unread before
    its screen is read or after: one is taken off a terminal, or handed on to its harness's by
    its wrapper, meanwhile.  One no terminal holds either time, not yet drawn, shows nowhere:
    lost, the owner's choice of 21 Oct 2026."""
    return (not pane_unread(seat) and field_clear(harness, pane_text(seat), last_prompt)
            and not pane_unread(seat))


def between_turns(name, harness, record, opened_at, pane=None, moving=False):
    """Is that seat, looked at afresh, the one `record` and `opened_at` were read for -- not
    closed, renamed, reopened or moved since -- with its harness's pane (`pane`, or the one a
    respawn would take) at its prompt with nothing in its composer, in no turn, asking nothing,
    showing no background work running, and its terminal given no keys for DRAFT_STILL, none
    unread?  A capture that failed shows none of that, nor does a terminal that cannot be
    asked.  Its harness is read on `record`: `moving`, a move's last look (`orch.launch`'s
    `still`), its record names the move already, so `record` is the one the harness it
    replaces runs on."""
    seat, now = orch.find(name), record if moving else config.session_records().get(name) or {}
    if (not seat or any(seat.get(key) for key in orch.CLOSED) or seat_closed_by_owner(name)
            or any(now.get(key) != record.get(key) for key in ("orchestrator", "account"))
            or (now.get("conversation") != record.get("conversation")
                and orch.seat_conversation(now, harness) != orch.seat_conversation(record, harness))
            or seat_read(name).get("opened_at") != opened_at):
        return False
    seat = dict(seat, pane=pane) if pane else _harness_session(seat)
    rc, tty = orch.tmux_out("display-message", "-p", "-t", _pane(seat), "#{pane_tty}",
                            socket=orch.seat_socket(seat))
    try:
        # a key its harness took is drawn long before: the kernel dates a read to 8 seconds
        quiet = rc == 0 and time.time() - os.stat(tty).st_atime >= DRAFT_STILL
    except (OSError, ValueError):
        return False
    pane = pane_text(seat)
    fresh = observed(name, harness, pane, seat_read(name), time.time(), record=record)
    return (quiet and fresh["state"] == "at_prompt" and not (fresh.get("screen_busy") or fresh.get("side"))
            and field_clear(harness, pane) and not fresh.get("holds")
            and not _turn_in_flight(harness, fresh)[0] and not pane_unread(seat))


def spent_on(cfg, model, provider, reading):
    """Whether `model` is out of window and of credits on the login of `provider` read as
    `reading`: credits left still answer turns."""
    return usage.model_exhausted(cfg, model, {provider: reading})[0]


def _last_user_prompt(name):
    """The last text the user side said in that seat's conversation (`Harness.said`), else None."""
    seat = notify.conversation_of(name)
    if not seat or not seat[3]:
        return None
    try:
        return _last_prompt(seat[0].said(*seat[1:]))
    except (OSError, ValueError, config.Error):
        return None


def _last_prompt(turns_said):
    last = next((turn.get("text") for turn in reversed(turns_said or ())
                 if isinstance(turn, dict) and turn.get("who") == "user"), None)
    return last if isinstance(last, str) and last.strip() else None


def _holds_refused_prompt(session, name, harness, cfg, *, pane=None, prompt=None, end=False):
    """The `(pinned session, prompt)` when `session`'s pinned pane holds nothing unread and
    `composer_holds(..., exact=True, end=end)` reads its composer as `_last_user_prompt(name)`
    (and `prompt`, when given), else None."""
    session = pinned(session)
    if not re.fullmatch(r"%[0-9]+", session.get("pane") or ""):
        return None
    current = _last_user_prompt(name)
    if (not current or prompt is not None and current != prompt or pane_unread(session)
            or composer_holds(name, session, current, cfg, exact=True, end=end, harness=harness,
                              pane=pane) != "line"):
        return None
    return session, current


def _resend_refused_prompt(session, name, harness, cfg, log):
    """Give a refused prompt its locked Enter when it stands alone in the seat's composer."""
    held = _holds_refused_prompt(session, name, harness, cfg)
    if not held:
        return False
    session, prompt = held
    return bool(type_checked(session, prompt, log, harness, pending=True,
                             guard=lambda: notify.session_lock(name),
                             veto=lambda held: _last_user_prompt(held) != prompt
                             or pinned(session) != session or pane_unread(session)))


def seat_account(cfg, session, harness, provider, pane, dry_run, log, records=None):
    """Keep a seat on its model's usable subscriptions, else on those of a model of its provider
    and harness it continues with, preserving its live conversation, on the run `records` its
    caller read, else its own read.

    A seat's home is the account it opened on (the usual login for a record that names
    none), and an idle one comes home once it has room again. Without a proven conversation
    id the running pane is the only copy: wait for its own account, then continue in place.
    A closed pane is never a request to start a turn. Report a relaunch out of a usage
    wait as "relaunched": its replacement pane can still be drawing when the wait clears.
    Report a prompt sent in place as "continued" so health reads the screen after Enter.
    Report a screen redrawn under the decision as "redrawn" so `settle_account` looks again.
    Report a wait for a reset that another provider's model may take over as "spent"
    (`restart_elsewhere`): no login of its provider takes the seat, and nothing a respawn would
    end or answer stands, as judged below.
    Report a seat the owner paused as "paused", left as it stands: a move begins its next turn.
    """
    name = session["name"]
    record = config.session_records().get(name)
    if (not record or provider not in cfg.get("providers", {})
            or session.get("legacy") or any(session.get(key) for key in orch.CLOSED)
            or seat_closed_by_owner(name)):
        return False
    if config.seat_paused(record):
        return "paused"
    live = seat_read(name)
    moved = None    # (words, when, prompt) of the failed turn that cleared an account move mark

    def failed_turn():
        failed = marked_events(harness, "failed")
        fact = hook_facts(name) if failed else {}
        _, event, _, when = hook_state(harness, fact) if failed else (None, "", "", None)
        words = str(fact.get("text") or "").strip() if event in failed else ""
        return words, when, prompted_at(name)

    def failed_since(since, line=..., reading=...):
        """Whether this turn's failure is confirmed after a prompt stamped after `since` (and
        `line`, when given, is that failure): from a `failed` hook fact with words where the
        manifest marks one, else from the error record's own end moment where the plugin keeps
        one, else from the plugin's `refused_at` turn and refusal moments."""
        if since is None:
            return False
        if not orch.harness_plugin(harness).keeps_errors:
            if not marked_events(harness, "failed"):
                # A harness keeping no error record and marking no `failed` event has neither a
                # hook fact nor an error record to clear the move's mark, so without reading its
                # store's turn and refusal moments (`refused_at`) a refusal on the login moved to
                # waits until the mark is given up after `MIDTURN_TRIES`.  Seen on the installed
                # ak, 30 Nov 2026, a real `agy` 1.5.20 seat on three logins, a loopback server
                # refusing the first two: the first login parked and the seat moved about 1.7 s
                # after the prompt; the second login refused at about 2.8 s; nothing more until
                # the mark was given up after its `MIDTURN_TRIES`, and the second login parked
                # and the seat moved to the third only at the third tick, about 253 s after the
                # prompt.  The owner, 19 Nov 2026: "Obvisouly the account should switch if
                # another has usage remaining. This should happen as fast as possible."; of
                # every harness, 26 Nov 2026: "All should work the same way with ak."
                span = recorded_refusal_at(harness, name)
                began, ended = (_stamp(span[0]), _stamp(span[1])) if span else (None, None)
                return bool(began is not None and ended is not None and since < began < ended)
            if reading is None:
                return False
            words, when, prompt = failed_turn() if reading is ... else reading
            return bool(words and prompt > 0 and since < prompt < when
                        and (line is ... or line == words))
        if not marked_events(harness, "failed"):
            # A harness whose manifest marks no `failed` event ends a refused turn with no hook
            # (measured on 0.172.0, 30 Nov 2026, every hook name its parser knows registered:
            # nothing fired in the 26 s after a spent-login refusal).  Without reading its
            # record's own end moment (`error_at`), a seat whose login moved to is spent too
            # stands on it under the move's mark until a tick's `switched turns` takes the mark
            # off and a later tick's `seat health` runs.  The owner, 19 Nov 2026: "Obvisouly the
            # account should switch if another has usage remaining. This should happen as fast as
            # possible."; of every harness, 26 Nov 2026: "All should work the same way with ak."
            text, ended = recorded_error_at(harness, name)
            ended, prompt = _stamp(ended), prompted_at(name)
            return bool(text and ended is not None and prompt > 0 and since < prompt < ended
                        and (line is ... or text == line))
        words, when, prompt = failed_turn()
        return bool(words and prompt > 0 and since < prompt < when
                    and recorded_error(harness, name, words=True) == words
                    and (line is ... or recorded_error(harness, name) == line))

    def moved_failed(standing, line=...):
        nonlocal moved
        # Its resumed transcript may still show the previous account's refusal while the move's
        # `midturn` mark stands (taken off only at `continue_turns`, after `seat health`).  When
        # the login moved to refuses that very turn, skipping here left it unparked past the
        # failed turn's look and the next tick's seat health (seen 28 Nov 2026, a 1.0.92 harness
        # in a real ak seat, a loopback server refusing both logins: the first refusal parked its
        # login and moved the seat 6.9 s after the prompt; the second login's refusal, 3.4 s
        # later, was heard as StopFailure, and the seat read `working · retrying: 402 Payment
        # Required` for 47 s and one seat-health pass, the second login not parked).  The owner,
        # 19 Nov 2026: "Obvisouly the account should switch if another has usage remaining. This
        # should happen as fast as possible."  A `failed` hook fact with words, heard after a
        # prompt stamped after the mark was made, whose words match the error the record ends on,
        # names this turn's failure instead.
        if not (isinstance(standing, dict) and standing.get("account")):
            return True
        mark_at = _stamp(standing.get("at"))
        if not orch.harness_plugin(harness).keeps_errors and marked_events(harness, "failed"):
            # A harness keeping no error record has no record that could still hold the previous
            # login's refusal: the `failed` fact is this turn's own, and `failure` reads its
            # words as the error; the reading that clears the mark stands for this pass.  The
            # owner, 19 Nov 2026: "Obvisouly the account should switch if another has usage
            # remaining. This should happen as fast as possible."; 26 Nov 2026: "All should
            # work the same way with ak."
            reading = moved or failed_turn()
            ok = failed_since(mark_at, line, reading)
            if ok and moved is None:
                moved = reading
            return ok
        return failed_since(mark_at, line)

    if not moved_failed(live.get("midturn")):
        return True
    asking_login = live.get("state") == "asking" and live.get("login")
    if live.get("state") == "asking" and not asking_login:
        return True       # a respawn would lose it; an open question is ak's record and stays
    accounts = config.accounts(cfg, provider)
    current = record.get("account") or config.DEFAULT_ACCOUNT
    home = record.get("home_account") or config.DEFAULT_ACCOUNT
    model = record["orchestrator"]
    waiting = live.get("usage_wait")
    try:
        prov = (staffing._cached_providers() if dry_run else usage.collect(cfg)).get(provider) or {}
    except (config.Error, OSError) as exc:
        log(f"WARN {name}: could not read {provider} usage: {exc}")
        return True
    readings = (prov.get("accounts") or {}) if accounts else {current: prov}
    # A login that ended takes no turn until it is signed in again: once a turn failed on it, it reads
    # as one whose plan is over and that turn as refused there, so what holds for a spent login holds,
    # among the others signed in that find this conversation, or with none.  Its wait keeps that
    # whatever the screen shows since, and only a yes ends it: no answer is none.  A provider's one
    # login holds every seat of its harness instead (`record_auth`).
    plugin = orch.harness_plugin(harness)
    login_failed = bool(accounts and config.lists(cfg, provider, current)
                        and auth_expired_on(harness, pane_tail(pane), name))
    answer = (plugin.seat_auth(current, provider)[0]
              if login_failed or (waiting or {}).get("signed_out") else True)
    signed_out = answer is not True
    if asking_login and not signed_out and not (waiting or {}).get("signed_out"):
        return True       # signed in, and never seen out: the dialog is its owner's
    if signed_out:
        talk = orch.seat_conversation(record, harness)
        with orch.for_seat(name):
            accounts = [a for a in accounts if a != current and a in readings and orch.resumable(record)
                        and orch.opened(harness, record.get("cwd"), talk, a)
                        and plugin.seat_auth(a, provider)[0] is True]
        readings = {**{a: readings[a] for a in accounts}, current: {"expired": True}}

    def spent(account):
        return spent_on(cfg, model, provider, readings.get(account, {}))

    def window(account):
        # Credits cost money, so a seat leaves them for a window that takes it.
        return not spent(account) and not usage.on_credits(
            cfg, model, {provider: readings.get(account, {})})

    def low(account):
        return bool(usage.model_low(cfg, model, {provider: readings.get(account, {})}))

    def unread(account):
        # A cancelled login fails its reading, and is not spent once its refusal's hour is over:
        # it drew an idle seat off a working login, to be refused again (replayed 22 Dec 2026).
        return usage.failed_without_window(cfg, model, readings.get(account, {}), time.time())

    def between(takes):
        """Move the seat to the first login in its order (`orch.account_order`) that `takes`
        and its harness opens a seat on, between turns: at its prompt, in no turn, holding no
        background work, its conversation its own.  Whether that settled the seat."""
        moves = sorted((a for a in orch.account_order(cfg, model, readings, home) if takes(a)),
                       key=unread)
        if not (moves and live.get("state") == "at_prompt" and not (live.get("screen_busy") or live.get("side"))
                and not holding(cfg, name, hook_facts(name), harness, record)
                and not _turn_in_flight(harness, live)[0] and orch.resumable(record)):
            return False
        if dry_run:
            log(f"would move {name} to {moves[0]}")
            return True
        target = next((a for a in moves
                       if orch.harness_plugin(harness).seat_auth(a, provider)[0] is True), None)
        if target is None:
            return False

        def still(pane=None):
            # The last look, the old harness taking no keys from it on (the owner's choice
            # of 21 Oct 2026: a prompt from the phone in that instant may be lost), and
            # still holding no background work a turn ended on since the first.
            return (not config.paused(name)
                    and between_turns(name, harness, record, live.get("opened_at"), pane)
                    and not holding(cfg, name, hook_facts(name), harness, record)
                    and moved_failed(seat_read(name).get("midturn")))
        with state_lock():
            if not still():
                return True
            try:
                # the turn a login since removed refused goes on here, unless that refusal was
                # acted on or the plan is done; its transcript still ends on it, charged to nobody
                _resume_on(cfg, name, log, target, refusal and not (handled or done), still)
                if refusal:
                    seat_write(name, usage_refusal={"line": line, "at": now, "handled": True})
            except orch.Kept:
                pass    # kept at its last look, as at its first: nothing failed
            except (config.Error, OSError) as exc:
                log(f"WARN {name}: {provider} account reopen failed: {exc}")
            return True

    failed = moved
    if failed is None and not orch.harness_plugin(harness).keeps_errors:
        # A harness keeping no error record (seen 28 Nov 2026, a 1.4.25 harness whose refusal
        # wraps over five rows on screen) hands its failed turn's words to its `failed` hook
        # fact.  Read once for this pass: a fact written later belongs to the next pass.
        # The owner, 19 Nov 2026: "Obvisouly the account should switch if another has usage
        # remaining. This should happen as fast as possible."; 26 Nov 2026: "All should work
        # the same way with ak."
        words, when, prompt = failed_turn()
        if words and prompt <= when:
            failed = (words, when, prompt)
    failed_fact = failed[0] if failed else None

    def failure(pane):
        """The error the seat's last turn ended on, its kind, and what starts it again."""
        return _turn_failure(harness, name, pane, failed_fact)

    line, outcome, cue = failure(pane)
    recorded = line
    if not moved_failed(seat_read(name).get("midturn"), recorded):
        return True
    refusal = signed_out and login_failed or outcome in (SPENT, LIMITED)
    if (not refusal and not waiting and live.get("state") in ("at_prompt", "draft")
            and not _turn_in_flight(harness, live)[0]):
        # A turn its harness wrapped up for the limit (`limit_ended`, its own note) refused
        # nothing, but its account is spent all the same, whatever the meters read yet.
        ended = limit_ended(harness, name)
        if ended:
            refusal, outcome, line = True, SPENT, f"wrap_up {ended}"
    now, listed = time.time(), config.lists(cfg, provider, current)
    done = done_unprompted(name, records, cfg=cfg, harness=harness, found=live)
    if done:
        if waiting and not dry_run:
            seat_write(name, usage_wait=None)
        if waiting or listed and (refusal or spent(current)):
            return True
        # Nothing to continue and no wait to suppress: the between-turns move
        # home below still applies, and starts no turn.
    observed = standing(name, live.get("usage_refusal"))
    if observed.get("handled") and (
            observed["at"] < (moved[2] if moved else prompted_at(name)) < (
                _stamp(live.get("hooked_at")) or 0) and not _turn_in_flight(harness, live)[0]
            or failed_since(observed["at"], recorded, failed)):
        # A provider refuses every turn of a spent model in the same words, so the words do not
        # make a refusal the one acted on: a prompt went in since, and its turn is over too --
        # until then the conversation still ends on the old one, whatever was heard mid-turn.
        # While the pane still draws a spinner, a `failed` hook fact whose own words confirm
        # this turn's refusal still proves it is new.
        observed = {}
    until = turns.try_again_at(line) if refusal else None
    handled = observed.get("line") == line and observed.get("handled")
    if not waiting and not listed:
        # A removed login is signed out. If no move is safe, the next tick tries again
        # without letting stall recovery type into the old pane.
        between(lambda a: not spent(a))
        return True
    if handled and not waiting and not spent(current):
        return True       # a consumed refusal is still history when its transcript is redrawn
    if refusal and not waiting and not spent(current) and outcome == LIMITED:
        # A bare 429 has to stand before it counts; a spent window is acted on at once, so
        # the seat never sits at its prompt reading idle while it is out of usage.
        if observed.get("line") != line:
            if not dry_run:
                seat_write(name, usage_refusal={"line": line, "at": now})
            return True
        if now - observed["at"] < STALL_WAIT:
            return True
    elif not refusal and observed and not observed.get("handled") and not dry_run:
        seat_write(name, usage_refusal=None)
    if not waiting and not refusal and not spent(current):
        # An idle seat comes home once home has a window, and leaves credits for any window; a
        # turn the limit ended goes on there, though the meters may not show that limit yet.
        # One whose account runs low moves to one that does not, between turns, so no turn of it
        # is cut off when that account is spent; with every one low it spends its own, and
        # it comes home only to room it would not leave again at once.  None of it cuts off
        # background work: that waits until the account is spent (owner, 24 Oct 2026).
        return between(lambda a: a != current and window(a) and not unread(a) and (
            not window(current) or not low(a) and (a == home or low(current))))
    if dry_run:
        log(f"would recover {name} on a {provider} account with room, or wait for its reset")
        return True
    owned = orch.resumable(record)
    eligible = {a: readings[a] for a in (accounts or [current]) if a in readings
                and not spent(a) and (owned or a == current)
                and (a != current or waiting or not refusal)}
    # A turn begun since the wait and not refused is the owner's, answered by its account:
    # no limit cut it, so it is never continued, reopened under or typed into.
    flight, began = _turn_in_flight(harness, live)
    own_turn = (flight and not refusal and waiting is not None
                and isinstance(began, (int, float)) and began > waiting["since"])
    # Keep the existing login when it has room again, or on its credits when no window takes
    # the seat; one answering the owner's turn needs no reading to show it works. Probe only
    # possible moves, in order, before the owner-action check: a slow adapter must not undo a
    # stop or typing.
    order = sorted(orch.account_order(cfg, model, eligible, home),
                   key=lambda a: (not window(a), not own_turn and unread(a), a != current))
    target = next((a for a in order if a == current
                   or orch.harness_plugin(harness).seat_auth(a, provider)[0] is True), None)
    moving = None   # the model it reopens on instead of its own
    parks = refusal and not waiting and not spent(current)
    # Expired deadlines and bare 429s stay local without parking (`if parks:` below).
    books = parks and not (until is not None and until <= now
                           or until is None and outcome == LIMITED)
    if target is None and owned and (not parks or books):
        # No login takes its model: it reopens on the first it continues with (`continue_marks`),
        # of its provider and harness, that a login has room for, on the first such login in that
        # model's order whose seat login passes -- unless `continue_with` would move it in place
        # on the login it is on, restarting nothing.  Where this pass is about to park `current`,
        # judge `current` on the reading `mark_exhausted` will write (`usage.with_refusal`), so a
        # refusal that parks every model on `current` never reopens there nor stops a move to a
        # spare login.  The owner, 1 Dec 2026, of the model marks of every role: "I want the following
        # main models, but if out of usage, then continue with the following model/s"; 19 Nov
        # 2026: "Obvisouly the account should switch if another has usage remaining. This should
        # happen as fast as possible."
        def ours(mark):
            try:
                entry = config.model(cfg, mark)
            except config.Error:
                return False    # an entry offered that names no model to run
            return (mark != model and mark in config.offered(cfg)
                    and (entry["provider"], entry["harness"]) == (provider, harness))

        planned = ({**readings, current: usage.with_refusal(
            cfg, provider, readings.get(current, {}), until=until, model=model, words=line,
            now=now)} if books else readings)
        marks = [mark for mark, _ in continue_marks(record, True) if ours(mark)]
        if not any(_continue_in_place(cfg, name, model, provider, current,
                                      planned.get(current, {}), mark) for mark in marks):
            target, moving = next((
                (a, mark) for mark in marks
                for a in orch.account_order(cfg, mark, planned, home)
                if not spent_on(cfg, mark, provider, planned.get(a, {}))
                and orch.harness_plugin(harness).seat_auth(a, provider)[0] is True),
                (None, None))

    def said(text):
        # The words and whose they are: a harness may keep redrawing a box's shading, while a
        # dim suggestion the owner accepts says the same words as their draft.
        return strip_sgr(text), screen_state(harness, text)

    with state_lock():
        # Slow meters must not undo a stop, rename, manual open or another launch.
        # `orch.stamp` writes only sighting dates (`orch.STAMP_KEYS`) that no decision here reads;
        # a tick's stamp landing between the read above and this lock used to make a failed turn's
        # look give up with nothing recorded.  Measured on installed ak 97c87422a, 2 Dec 2026 (a
        # real seat on two logins, a loopback server refusing both, every look's reads logged):
        # 2 of 62 runs left the second login's refusal to a tick (parked 80 s after the prompt),
        # the stamp landed within 30 ms of the second refusal's decision in 7 of 8 logged runs,
        # and a stamp written between the read and the lock left it unhandled in 3 of 3 runs.  The
        # owner, 19 Nov 2026: "Obvisouly the account should switch if another has usage remaining.
        # This should happen as fast as possible."; of every harness, 26 Nov 2026: "All should
        # work the same way with ak."
        current_seat = orch.find(name)
        current_live = seat_read(name)
        if (seat_closed_by_owner(name)
                or not (current_record := config.session_records().get(name))
                or {k: v for k, v in current_record.items() if k not in orch.STAMP_KEYS}
                != {k: v for k, v in record.items() if k not in orch.STAMP_KEYS}
                or current_live.get("opened_at") != live.get("opened_at")
                or current_live.get("usage_wait") != waiting
                or not moved_failed(current_live.get("midturn"), recorded)
                or not current_seat or current_seat.get("legacy")
                or current_seat.get("created") != session.get("created")
                or any(current_seat.get(key) for key in orch.CLOSED)):
            return True
        current_seat = _harness_session(current_seat)
        if session.get("pane") and current_seat.get("pane") != session["pane"]:
            return True
        if own_turn and target is not None:
            # Ending a wait types nothing: a pane redrawn meanwhile, as a working harness's
            # spinner is every second, never keeps it, but a refusal of that turn since does.
            if (target == current and not moving
                    and failure(pane_text(current_seat))[1] not in (SPENT, LIMITED)):
                seat_write(name, usage_wait=None, usage_refusal=observed or None)
            return True       # a move to another account waits for that turn's end
        if said(pane_text(current_seat)) != said(pane) or seat_read(name).get("stall_over") != live.get("stall_over"):
            return "redrawn"  # nor typing, nor an alert where its owner typed past one meanwhile
        if parks:
            # The host may have slept through the deadline. Never replace that old
            # refusal with a new shared-cache park; retry it once in the existing pane.
            if until is not None and until <= now:
                if type_into(current_seat, keystroke(harness, cue), log, asked=True):
                    seat_write(name, usage_refusal={"line": line, "at": now, "handled": True})
                return True
            # A bare 429/rate limit is not proof a subscription is empty. Retry the
            # stable error locally; only a spent window or deadline parks an account.
            if until is None and outcome == LIMITED:
                if observed.get("told") or holds_typing(name):
                    return True     # a stall, and an open question is never a reason to type
                if now - observed["at"] >= GIVE_UP:
                    if tell_stall(name, observed, stuck_notice(name, harness), log):
                        seat_write(name, usage_refusal={**observed, "told": now})
                elif now - observed.get("nudged_at", 0) >= NUDGE_EVERY:
                    if type_into(current_seat, keystroke(harness, cue), log):
                        seat_write(name, usage_refusal={**observed, "nudged_at": now})
                return True
        # An unrecognized screen can count as in flight with no known start. It does
        # not turn an idle seat's existing wait into a cut-off turn.
        continuing = bool((waiting or {}).get("continue") or refusal
                          or flight and not own_turn and (not waiting or began is not None)
                          or limit_ended(harness, name))
        # A `restores_prompt` harness puts a refused prompt back into its field.  Measured
        # 3 Dec 2026 (real 2.4.3 harness in a sealed box, two logins, the first refusing
        # for its free limit): the prompt was back 0.2 s after the refusal, and the seat
        # stood on the spent login for the 90 s watched.  Two attempts on 7 Dec 2026 failed
        # three reviews each after adding field readings of their own, so this asks the
        # same `_holds_refused_prompt` question `_resend_refused_prompt` asks, and checks
        # it again at the move's last look.  The owner, 19 Nov 2026: "Obvisouly the account
        # should switch if another has usage remaining. This should happen as fast as
        # possible."; 5 Nov 2026: "the text in the input field should never be deleted";
        # 7 Dec 2026: "Build the switch" and "Build: spacing-only edits may be lost".  A prompt
        # taller than the field shows only its last rows, no mark for those above (measured
        # 8 Dec 2026: 16 text rows at most in a 50-row pane, 13 in 40), so more than one row of
        # its end moves the seat too (`end`), an edit above them lost with the move.  The owner,
        # 9 Dec 2026: "Move on a matching end"; asked whether the comparison may ignore all
        # whitespace or should be narrowed to runs of spaces: "Keep as built".
        restored = None
        if (target is not None and (owned or continuing)
                and (draft := composer_draft(harness, pane)) != ""
                and not (owned and login_chooser(harness, pane))
                and not (restores_prompt(harness) and (target != current or moving) and owned
                         and refusal and (until is None or until > now)
                         and (restored := _holds_refused_prompt(current_seat, name, harness, cfg,
                                                                pane=pane, end=True)))):
            if _beside(harness, pane):
                # closed as for a line, for good where its program restarts
                with notify.session_lock(name):
                    drawn = pane_text(current_seat)
                    aside = _beside(harness, drawn)
                    if not aside or not (config.paused(name) or asking(name, harness, drawn)
                                         or pane_unread(current_seat)) and _put_away(
                                             current_seat, harness, aside):
                        return "redrawn"
                if waiting and seat_editor(current_seat, cfg):
                    return "deferred"   # a later pass closes it; without ak's editor only its owner can
            if (waiting and target == current and not moving and continuing and draft
                    and restores_prompt(harness)
                    and _resend_refused_prompt(current_seat, name, harness, cfg, log)):
                if refusal:
                    observed = {"line": line, "at": now, "handled": True}
                seat_write(name, usage_wait=None, usage_refusal=observed or None)
                return "continued"
            if waiting:
                # A line ak typed itself, awaiting its Enter `KEY_GAP` later, is not the owner's draft: leave
                # the wait as it stands. Measured on 4 Dec 2026, a 1.0.100 harness in a sealed box, ak 6a43f2b27,
                # one login whose usage had come back: the tick typed `/rename acme` 0.37 s in, `seat_account`
                # read it 0.40 s later and held for the field (`needs you` for 0.7 s), Enter went at 0.90 s, and
                # the same tick relaunched at 1.45 s (1 of 2 runs). The owner, 19 Nov 2026: "seems like a bug in
                # ak, where this shows needs you even through its just asking what I want to do."; of every
                # harness, 26 Nov 2026: "All should work the same way with ak."
                if draft and _held_own_line(name, harness, current_seat, cfg, mark=current_live.get("midturn"), pane=pane, owner=False):
                    return "deferred"
                action = ("clear the screen or input field" if draft is None
                          else "empty the input field")
                deferred = {**waiting, "reason": f"{provider} usage is back; {action} to resume",
                            "field_deferred": True}
                deferred.pop("until", None)
                if not waiting.get("field_deferred"):
                    log(f"{name}: usage is back; waiting for an empty input field before resuming")
                if waiting != deferred:
                    seat_write(name, usage_wait=deferred)
                return True
            if not moving:
                return True
            # No login takes the seat's own model: fall through to book the refusal and record
            # its wait, holding the fallback until the field is empty.
            target = moving = None
        marked = None
        if parks:
            marked = usage.mark_exhausted(cfg, provider, until=until,
                                          account=current if accounts else None, model=model,
                                          words=line)
        if refusal:
            observed = {"line": line, "at": now, "handled": True}
            seat_write(name, usage_refusal=observed)
        owed = bool((waiting or {}).get("owed"))     # a line held for it (`type_at_prompt`)
        wait = {"since": waiting["since"] if waiting else now, "continue": continuing,
                **({"owed": True} if owed else {}), **({"signed_out": True} if signed_out else {})}
        if target is not None:
            checked = False
            try:
                if owned:
                    # the last look, its keys frozen: text typed since keeps the seat too, as do
                    # keys its terminals hold unread (`nothing_to_lose`), over a put-back prompt
                    # asked again once its screen is read
                    def still(at):
                        nonlocal checked
                        checked = True
                        bound = restored[0]["pane"] if restored else current_seat.get("pane")
                        target_seat = dict(current_seat, pane=at)
                        ok = (not config.paused(name)
                              and (not bound or at == bound)
                              # signed in again meanwhile, its owner may have begun another turn
                              and (not (signed_out and login_failed)
                                   or auth_expired_on(harness, pane_tail(pane_text(target_seat)), name))
                              and (bool(_holds_refused_prompt(target_seat, name, harness, cfg,
                                                              prompt=restored[1], end=True))
                                   and not pane_unread(target_seat)
                                   if restored else nothing_to_lose(target_seat, harness)))
                        return ok
                    try:
                        _resume_on(cfg, name, log, target, continuing, still, moving)
                    except orch.Kept:
                        # the refusal goes back as found, raising what fails it as put-backs do
                        with seat_lock(name):
                            _seat_put(name, seat_read(name), {"usage_refusal": live.get("usage_refusal")})
                        return True
                elif continuing and not type_into(current_seat, keystroke(harness, cue), log,
                                                  asked=True):
                    return True
            except (config.Error, OSError) as exc:
                reason = f"{provider} account reopen failed: {exc}"
                if not waiting or waiting["reason"] != reason:
                    log(f"WARN {name}: {reason}")
                if (owned and waiting and not checked and target != current
                        and current not in (accounts or [config.DEFAULT_ACCOUNT])):
                    # Before the frozen last look no respawn ran: keep the wait on disk intact
                    # so a failed preparation off a removed login never drops its reason or until.
                    return True
                seat_write(name, usage_wait={**wait, "reason": reason})
                return True
            seat_write(name, usage_wait=None, usage_refusal=observed or None)
            if owned:
                return "relaunched"
            return "continued" if continuing else True
        # Each account needs all of this model's spent windows and parking refusals back.
        # Scoped meters and refusals belonging to another model postpone no reset.
        resets = []
        for account in (accounts or [current]) if owned else [current]:
            reading = readings.get(account, {})
            ends = [usage.back_at(cfg, model, reading, now)]
            if account == current:
                ends.append(marked)
            ends = [end for end in ends
                    if isinstance(end, (int, float)) and not isinstance(end, bool) and end > now]
            if ends:
                resets.append(max(ends))
        until = min(resets) if resets else (waiting or {}).get("until", 0)
        guessed = not resets and (waiting or {}).get("guessed", False)
        if usage._timestamp(until) is None or until <= now or (when := usage._format_clock(until)) is None:
            until, guessed = now + usage.DRY_FOR, True
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(until))
        reason = f"{provider} out of usage until {when}"
        ends = {"until": until, **({"guessed": True} if guessed else {})}
        if signed_out and not accounts and (answer is False or waiting and not waiting.get("until")):
            reason, ends = login_reason(harness), {}    # none other is signed in: its owner alone ends it
        if not waiting:
            log(f"{name}: {reason}")
        seat_write(name, usage_wait={**wait, "reason": reason, **ends})
        # Said here, under every look above, as a restart elsewhere respawns the pane: its own
        # conversation (a handover reads it), a turn to go on or a line owed, no turn the owner
        # began since, no text outside the handover and no question of its own open (the restart
        # would answer it).
        return "spent" if (owned and (continuing or owed) and not own_turn
                           and field_clear(harness, pane, lambda: _last_user_prompt(name))
                           and not owner_question(notify.last(name))) else True


def dismiss(session, harness):
    """Put away what a rule with an `answer` reads that seat's screen as -- a menu its harness
    draws at a spent window -- before a look, which then reads the seat as it stands under it.
    Its rows are read as the terminal draws them, never joined (`-J`): a row that wraps is no
    such screen.  As `_asks` says yes: under the seat's send lock, on the pane tmux pins it to
    (`pinned`), the rule's key goes there only while a read there again finds that same rule and
    its terminal holds no input unread, which would reach the screen first; then reads, for
    DISMISS_WAIT at most, wait for one tmux gave, not blank, to find no such rule, answering any
    other such rule drawn in its place the same way (each rule at most once a call, restarting
    the wait).  Never on a closed seat, whose pane still shows what its harness drew last, nor
    on a legacy one: ak types nothing on the owner's own server.  Return the `rule_key` of each
    rule tmux took a key for (empty when none was sent)."""
    if (not any(rule["answer"] for rule in screen(harness)["rules"]) or session.get("legacy")
            or any(session.get(key) for key in orch.CLOSED)):
        return set()

    def drawn(timeout=None):
        # whether tmux gave a screen, not blank, and the rule with an `answer` it reads as
        rc, rows = orch.tmux_out("capture-pane", "-p", "-e", "-t", _pane(session),
                                 socket=orch.seat_socket(session), timeout=timeout, rows=True)
        shown = rc == 0 and not side_chat(harness, rows) and bool(strip_sgr(rows).strip())
        rule = screen_rule(harness, rows)[0] if shown else None
        return shown, rule if rule and rule["answer"] else None

    seen = drawn()[1]
    if seen is None:
        return set()
    session = pinned(session)
    if not re.fullmatch(r"%[0-9]+", session.get("pane") or ""):
        return set()      # unpinned, `=name:` is whichever pane the owner selects next
    sent, took = [], set()

    def send(rule, deadline=None):
        def left():
            return None if deadline is None else deadline - time.monotonic()

        if (budget := left()) is not None and budget <= 0:
            return False
        if drawn(budget)[1] != rule:
            return False
        if (budget := left()) is not None and budget <= 0:
            return False
        prev = getattr(_UNREAD_TIMEOUT, "value", None)
        _UNREAD_TIMEOUT.value = budget
        try:
            unread = pane_unread(session)
        finally:
            _UNREAD_TIMEOUT.value = prev
        if unread or (budget := left()) is not None and budget <= 0:
            return False
        # Record before invoking tmux: a killed or timed-out client can still have queued the key.
        sent.append(rule)
        if orch.tmux_out("send-keys", "-t", _pane(session), rule["answer"],
                         socket=orch.seat_socket(session), timeout=budget)[0]:
            return False
        took.add(_rule_key(harness, rule))
        return True

    with notify.session_lock(session["name"]):
        if not send(seen):
            return set()
        # A dismissed dialog can draw another answerable rule in its place: a 0.172.0 harness
        # refused at a workspace spend cap draws `Request increase?`, then `Approaching rate
        # limits` (`asking.limit`) on its Escape.  Measured on 2ddb06785, 1 Dec 2026 (real
        # 0.172.0 seat, two logins, loopback spend-cap refusal, no rig tick; times from prompt):
        # dialog at 1.1 s, Escape at 2.35 s, chooser at 2.42 s, `needs you` at 7.55 s after
        # DISMISS_WAIT, tick's Escape at 7.70 s, login parked at 8.29 s; answering it here:
        # dialog at 2.05 s, Escape at 2.85 s, chooser's Escape at 3.39 s, gone at 3.46 s,
        # `needs you` never published, seat moved at 6.0 s.  The owner, 19 Nov 2026:
        # "seems like a bug in ak, where this shows needs you even through its just asking what
        # I want to do. Should always pick stop and wait for limit to reset" and "Obvisouly the
        # account should switch if another has usage remaining. This should happen as fast as
        # possible."; of every harness, 26 Nov 2026: "All should work the same way with ak."
        deadline = time.monotonic() + DISMISS_WAIT
        while (left := deadline - time.monotonic()) > 0:
            shown, rule = drawn(left)
            if shown:
                if rule is None:
                    break
                if rule not in sent and send(rule, deadline):
                    deadline = time.monotonic() + DISMISS_WAIT
                    continue
            if (wait := deadline - time.monotonic()) > 0:
                time.sleep(min(SENT_POLL, wait))
        return took


def put_away(name, unasked, taken=None):
    """Have its harness put away the questions it draws queued over that seat's composer which the
    seat has just taken back, all or those in the words `taken`. Drawn on, they would ask until
    its turn ends. `unasked` is what its record held before, in the order asked.

    Their owner's own keys for it (`[screen] queue_skip`) go in one go to the pane its launch made,
    and only while a read there finds no more of them drawn than can still be, each of which gets
    its skip, drawn by then or not, or, where some stay, exactly as many.  Nor may its record hold
    one asked since: it is there before its card is (`keep_questions`), and waits for the record's
    lock while the keys go.

    One that is open goes too where all go, but not one they have typed in, who may be halfway to an
    answer.  Where some stay, an open queue is left alone: a key of theirs on its way there changes which
    card the next one meets.  They can open it at any moment, type or answer, so tmux itself looks as it
    sends (`queue_shut`, `queue_open`), and whether it would hand the keys on to other panes."""
    gone = [taken is None or q["text"] in taken for q in questions.unskipped(name, questions_kept(unasked)) if q["id"]]
    if not any(gone):
        return
    harness = seat_model(config.load(), name)[0]
    block = screen(harness) if harness else {}
    server = os.environ.get(orch.SOCKET_ENV, orch.home_socket())   # empty names the owner's server
    if not server or not block.get("queue_skip"):
        return
    pane = orch.running_pane(name, server)
    if not pane:
        return
    seat = {"name": name, "pane": pane}
    text = pane_text(seat)
    _, rule, evidence = screen_state(harness, text)
    drawn = rule == notify.QUEUED_RULE and notify._visible_queued(text, evidence) or 0
    opened = not notify.shut_count(evidence)
    ready = block.get("queue_open" if opened else "queue_shut")
    if (not ready or opened and not all(gone) or side_chat(harness, text)
            or not (0 < drawn <= len(gone) if taken is None else drawn == len(gone))):
        return
    there, skip, back = block["queue_skip"]
    if all(gone):
        send = [there] + [skip] * len(gone)
    else:
        home = [back] * len(gone)       # from any card, as it opens at the one its owner left it at
        last = len(gone) - gone[::-1].index(True)
        send = [there, *home, there, *(skip if each else there for each in gone[:last]), *home]
    with seat_lock(name):
        record = seat_read(name)        # one that cannot be read may hold a new one
        now, before = ({(q["id"], q.get("at"), q["text"]) for q in questions_kept(held)} for held in (record.get("unasked"), unasked))
        if record and now <= before and pane_unread(seat) is False:
            orch.tmux_out("if-shell", "-F", "-t", pane, f"#{{?#{{pane_synchronized}},0,{ready}}}",
                          " ".join(("send-keys -t", pane, *send[opened:])), socket=server)


def settle_account(cfg, session, log, records=None):
    """`seat_account` on a fresh look at that seat: an older look may still say it is asking.

    Where a pass stops for a screen redrawn under it (`"redrawn"`), capture and look again until
    a pass answers otherwise or `RECORD_WAIT` has passed since its first pass.  A harness may
    leave `working` and fire its failed-turn hook before drawing the refusal: measured on
    3 Dec 2026 in a sealed box with no tick (ak ba64bafd2, real 2.4.3 harness, loopback
    provider refusing the usual login's key, second login with room), the harness saved the refusal
    at P+0.15 s, fired StopFailure at P+0.17 s, and drew it after.  Compiled modules captured
    before the draw and hit "nor typing" with nothing recorded in 5 of 5 runs (the seat stood on
    the spent login for the 30 to 90 s watched); uncompiled captured after and moved at P+2.2 to
    3.2 s in 3 of 3 runs; looking again on the redrawn screen parked at P+1.6 s, moved at
    P+2.8 s, and answered on the second login at P+4.9 s.  The owner, 19 Nov 2026: "Obvisouly
    the account should switch if another has usage remaining. This should happen as fast as
    possible."; of every harness, 26 Nov 2026: "All should work the same way with ak."
    """
    harness, provider = seat_model(cfg, session["name"])
    until, first = time.monotonic() + RECORD_WAIT, True
    while True:
        seat = _harness_session(session)
        if not config.paused(seat["name"]):
            dismiss(seat, harness)
        with announcing(seat["name"]):
            pane = pane_text(seat)
            look_at(seat, cfg=cfg, pane=pane)
        answer = seat_account(cfg, seat, harness, provider, pane, False, log, records)
        if answer != "redrawn" or (left := until - time.monotonic()) <= 0:
            return answer
        if first:
            first = False
            continue
        time.sleep(min(0.05, left))
        if time.monotonic() >= until:
            return answer


def usage_waits(cfg, state, log):
    """Settle each seat waiting for usage again, on the reading the usage refresh has just made:
    seat health settled it on the one before, so a seat this one frees goes on in this tick, not
    the next.  One out of login (an `auth` stall) is left alone, as `health` leaves it; one it
    leaves waiting moves to an orchestrator it continues with that can run, and one waiting for
    no usage on such an orchestrator back to its main where that has usage (`continue_with`);
    one that moved nowhere and that it found spent restarts on another provider's model it
    continues with, or its main (`restart_elsewhere`)."""
    changed, reopened = {}, []
    for session in orch.sessions():
        name = session["name"]
        waiting = seat_read(name).get("usage_wait")
        if state["stalls"].get(name, {}).get("kind") == "auth":
            continue
        if not waiting:
            continue_with(cfg, name, None, log)
        else:
            outcome = settle_account(cfg, session, log)
            after = seat_read(name).get("usage_wait")
            if (after and outcome != "deferred" and continue_with(cfg, name, after, log)
                    or outcome == "spent" and restart_elsewhere(cfg, name, log)):
                continue    # the move ended its wait, told its turn to go on and drew its bar
            if after != waiting:
                changed[name] = _harness_session(session), not after and outcome != "relaunched"
                if not after:
                    reopened.append(name)
    # ... and told to go on now where its harness took no first prompt: `switched turns`, which
    # tells seat health's, has run this tick, and no other mark may have a second try in it
    for name in continue_turns(cfg, log, accounts=True, names=reopened):
        del changed[name]    # the prompt already published the new screen
    if changed:
        records = _health_records()
        for session, look in changed.values():
            _announce_health(session, cfg, state, records, look=look)


def _continue_in_place(cfg, name, left, provider, account, reading, mark):
    """Whether `continue_with` moves seat `name` (on `left` of `provider`, whose login `account`
    reads `reading`) to `mark` in place: `account` still listed (`config.lists`), `mark` offered,
    of that provider, not `left`, with room on `reading`, and with lines `orch.switch_in_place`
    can type (`orch.switch_lines`, which also refuses another harness or a default or unswitchable
    model)."""
    if not config.lists(cfg, provider, account):
        return False
    try:
        return (mark != left and mark in config.offered(cfg)
                and config.model(cfg, mark)["provider"] == provider
                and not spent_on(cfg, mark, provider, reading)
                and bool(orch.switch_lines(cfg, name, mark)))
    except config.Error:
        return False    # an entry offered that names no model to run


def _paused(cfg, name, harness, record, opened, *, moving=False):
    """Whether that seat is between turns, waiting for nothing, holding nothing and asked nothing."""
    def paused(pane=None):
        live = seat_read(name)
        return (not live.get("usage_wait") and not live.get("stopped_at")
                and between_turns(name, harness, record, opened, pane, moving=moving and bool(pane))
                and not holding(cfg, name, hook_facts(name), harness, record)
                and not owner_question(notify.last(name)))
    return paused


def continue_with(cfg, name, waiting, log):
    """Move that seat in place (`orch.switch_in_place`), `waiting` out of usage, to the first
    orchestrator its record continues with, off one of those to the model a move off left
    (`back_to`) first, and, `waiting` None, from one of those back to that one where its login
    was read since that move (`usage.read_since`), so never to one cancelled: one that is not
    the one it runs, is offered and on, is of that
    one's provider and is not spent on the login the seat is on (`spent_on`); one its harness
    takes only by a restart is passed over, but a main on another harness, which it is
    restarted on between turns (`restart_elsewhere`).
    Its record keeps the model it left (`back_to`) where it holds none, through a move back, so
    one its harness refused, its record put back (`follow_model`), is made again; and when it
    moved (`auto_moved_at`): a seat moved less than DRY_FOR ago is not moved, so a refused move
    is not made again at once.  Under the lock a settling decides and sends under
    (`seat_account`), so a turn is told to go on by one of them.  Whether it moved.

    The owner, 1 Dec 2026, of the model marks of every role: "I want the following main models,
    but if out of usage, then continue with the following model/s"."""
    try:
        record = config.load_session(cfg, name, required=False) or {}
        left, back_to = record.get("orchestrator"), record.get("back_to")
        marks, moved = continue_marks(record, waiting), _stamp(record.get("auto_moved_at")) or 0
        # a deferred wait has usage back: only text in its field holds it
        if (not marks or (waiting or {}).get("field_deferred")
                or moved > time.time() - usage.DRY_FOR):
            return False
        provider, harness = config.model(cfg, left)["provider"], config.model(cfg, left)["harness"]
        main = None if waiting else config.model(cfg, back_to)
        if main and main["harness"] != harness:
            return restart_elsewhere(cfg, name, log, waiting)
        def holding_own(seat, conf, mark):
            pane = seat and orch.launch_pane(name, orch.seat_socket(seat))
            return bool(waiting and pane and _held_own_line(name, harness, dict(seat, pane=pane), conf, mark=mark, owner=False))
        if holding_own(orch.find(name), cfg, seat_read(name).get("midturn")):
            return False
        prov = usage.collect(cfg).get(provider) or {}
    except (config.Error, OSError):
        return False    # a record or model that cannot be read moves nowhere
    account = seat_subscription(cfg, provider, record)     # the login `refused` holds it to
    reading = prov if account is None else (prov.get("accounts") or {}).get(account, {})
    if (waiting or {}).get("signed_out"):
        reading = {"expired": True}     # its login takes no other model either (`seat_account`)

    for mark, home in (each for each in marks if (waiting or usage.read_since(reading, moved))
                       and _continue_in_place(cfg, name, left, provider, account, reading, each[0])):
        chosen = {"orchestrator": mark, "auto_moved_at": None,
                  **({"back_to": back_to or left} if waiting else {})}

        def refused(saved, mark=mark, home=home, chosen=chosen):     # judged again as taken
            held, seat = config.load_session(saved, name, required=False) or {}, orch.find(name)
            # the wait (none for a move back), the login read above, the mark as the record and
            # the config now judge it on that reading, and each model's harness (its pane), id
            # (its lines) and provider as the tick took them
            if ((live := seat_read(name)).get("usage_wait") != waiting or seat_stopped_at(name)
                    or seat_closed_by_owner(name)
                    or not seat or any(seat.get(key) for key in orch.CLOSED)
                    or holding_own(seat, saved, live.get("midturn"))
                    or (held.get("orchestrator"), held.get("back_to"), held.get("account"))
                    != (left, back_to, record.get("account"))
                    or (mark, home) not in continue_marks(held, waiting)
                    or not _continue_in_place(saved, name, left, provider, account, reading, mark)
                    or any(config.model(saved, each)[key] != config.model(cfg, each)[key]
                           for each in (left, mark) for key in ("harness", "model", "provider"))):
                return f"its wait, its seat, its record or {mark} changed meanwhile"
            chosen["auto_moved_at"] = time.time()     # take_move writes `chosen` once judged
            return ""
        with state_lock():
            said = orch.switch_in_place(cfg, name, chosen, None, refused)
        if said is None:
            continue
        log(f"WARN {name} stays on {left}: {said}" if said else
            f"moved {name} from {left} to {mark}, " + (
                "its main, which has usage again" if home
                else f"which it continues with: {waiting['reason']}"))
        return not said
    if (waiting or account is None or back_to == left or back_to not in config.offered(cfg)
            or main["provider"] != provider or not orch.resumable(record)
            or config.lists(cfg, provider, account) and usage.read_since(reading, moved)
            and not spent_on(cfg, back_to, provider, reading)):
        return False
    readings, home = prov.get("accounts") or {}, record.get("home_account") or config.DEFAULT_ACCOUNT
    moves = [a for a in orch.account_order(cfg, back_to, readings, home)
             if a != account and usage.read_since(readings[a], moved)
             and not spent_on(cfg, back_to, provider, readings[a])]
    paused = _paused(cfg, name, harness, record, seat_read(name).get("opened_at"))
    target = (next((a for a in moves if orch.harness_plugin(harness).seat_auth(a, provider)[0] is True), None)
              if moves and paused() else None)
    if target is None:
        return False
    def still(pane=None):
        try:
            return (paused(pane) and target in config.accounts(saved := config.load(), provider)
                    and back_to in config.offered(saved)
                    and (back_to, True) in continue_marks(config.session_records().get(name) or {}, None)
                    and all(config.model(saved, m)[k] == config.model(cfg, m)[k]
                            for m in (left, back_to) for k in ("harness", "model", "provider")))
        except (config.Error, OSError):
            return False
    with state_lock():
        if not still():
            return False
        try:
            _resume_on(cfg, name, log, target, False, still, back_to, home=True)
        except (orch.Kept, config.Error, OSError) as exc:
            if not isinstance(exc, orch.Kept):
                log(f"WARN {name}: {provider} account reopen failed: {exc}")
            return False
    log(f"moved {name} from {left} to {back_to}, its main, which has usage again")
    return True


def continue_marks(data, waiting):
    """(where that seat record moves now, whether to its main), each once: `waiting` out of
    usage, to its main first where it runs one it continues with, then to those; else back to
    its main alone, DRY_FOR after the move off it.  A paused one moves nowhere."""
    if config.seat_paused(data):
        return []
    held = (data.get("continue_with") or {}).get("orchestrator") or ()
    # The owner, 3 Dec 2026: "when the main model comes back, then the system should switch
    # automatically back from the fallback model": only off a model a move off took it to,
    # first where one of those is spent too, and DRY_FOR after, which `refused` judges again
    # (a compare, as a stamp may be any int)
    main, moved = data.get("back_to"), _stamp(data.get("auto_moved_at"))
    back = [(main, True)] if main and data.get("orchestrator") in held else []
    if waiting:
        return back + [(each, False) for each in held if (each, True) not in back]
    return back if moved is not None and moved <= time.time() - usage.DRY_FOR else []


def restart_elsewhere(cfg, name, log, waiting=True):
    """Restart that seat, waiting where no login of its provider takes it (`seat_account`'s
    "spent", the one judgement of whether it may), on the first model it moves to now
    (`continue_marks`) of another provider whose login the move picks has usage, by the owner's
    move (`orch.switch_orchestrator`): outside the lock, as it ends in `forget`, which takes it.
    A move that failed is made again by the next tick finding the seat spent, as a failed reopen
    of another login is (`seat_account`), and one its pane frozen for the respawn (`still`)
    finds with something to lose (`nothing_to_lose`).  `waiting` None, one waiting for nothing
    back to its main (`continue_with`): only onto a login read since it moved, and only
    paused, as the tick looks and again on that frozen pane; else the next tick looks again.
    Whether it moved."""
    try:
        record = config.load_session(cfg, name, required=False) or {}
        left, providers = record.get("orchestrator"), usage.collect(cfg)
        provider, harness = config.model(cfg, left)["provider"], config.model(cfg, left)["harness"]
    except (config.Error, OSError):
        return False    # a record, model or reading that cannot be read moves nowhere
    opened = seat_read(name).get("opened_at")

    # on the record and harness the tick read: by the last look (`pane`) the seat's names its main
    paused = _paused(cfg, name, harness, record, opened, moving=True)
    # a waiting one's last look reads its frozen pane on ak's own server, the only one a launch
    # replaces a harness on unasked (`orch.launch`), listing no server: a stalled one would
    # outlast the freeze (FROZEN_MOST), refusing the respawn
    def still(at, said):
        if config.paused(name):
            return False
        if not waiting:     # the move picks its login again: only the one judged below
            return paused(at) and (config.session_record(name) or {}).get("account") == account
        return nothing_to_lose({"name": name, "pane": at}, harness, lambda: _last_prompt(said))

    for mark, home in continue_marks(record, waiting):
        try:
            other = config.model(cfg, mark)["provider"]
            if waiting and other == provider:
                # its own provider's is moved to in place (`continue_with`), but the main a
                # return comes for, on another harness, which `continue_with` sends here
                continue
            theirs, moved = providers.get(other) or {}, _stamp(record.get("auto_moved_at")) or 0
            if not waiting:     # a login not read since would lead on the room it kept
                theirs = {**theirs, "accounts": {
                    a: each for a, each in (theirs.get("accounts") or {}).items()
                    if usage.read_since(each, moved)}}
                providers = {**providers, other: theirs}
            # a note: off, not installed, or no login of its provider signed in
            note, account = orch._switch_plan(cfg, name, mark, providers)
            read = theirs if account is None else (theirs.get("accounts") or {}).get(account, {})
            if (note or spent_on(cfg, mark, other, read)
                    or not (waiting or usage.read_since(read, moved))):
                continue
        except (config.Error, OSError):
            continue    # a model that cannot be read
        # The owner, 8 Dec 2026, asked whether a session whose provider is out of usage should
        # continue on a continue-with model of another provider: "Yes, restart both ways": "When
        # no same-provider ▒ model has usage, a waiting session restarts on the other
        # provider's ▒ model from a handover file, and restarts back onto its main once the
        # main has usage."  The owner's move, asking nothing; one onto its main keeps none.
        # And approved, 8 Dec 2026, that one waiting for nothing "moves back only between turns,
        # so nothing is cut": a waiting one's turn is cut already, or over with a line owed it.
        # A side chat ends with the program it is open in: it keeps the one that waits for
        # nothing, while the other would stand still until its provider's reset.
        if config.paused(name) or not (waiting or paused() and not orch.side_chat_kept(name)):
            return False
        try:
            said = orch.switch_orchestrator(
                cfg, name, mark, providers, main=None if home else record.get("back_to") or left,
                still=still, resumes=home)
        except (config.Error, OSError) as exc:
            said = orch._one_line(exc)
        log(f"WARN {name} moving from {left} to {mark}: {said}" if said else
            f"moved {name} from {left} to {mark}, " + (
                "its main, which has usage again" if home else "which it continues with"))
        return not said
    return False


def _health_records(dry_run=False):
    from . import menu as menu_mod   # here, not at the top: the menu draws without the tick
    # One pass for all live seats rechecks the stamps from merge checks.
    try:
        return menu_mod.run_records(cache=False)
    except (config.Error, OSError, ValueError):
        return None     # a failed read is not a seat with no runs


def _announce_health(session, cfg, state, records, harness=None, *, look=False):
    announce_state(session, cfg=cfg, look=look, harness=harness,
                   auth_out=state.get("auth_out") or {}, gh_out=state.get("gh_out") or {},
                   token_out=state.get("worker_tokens"), stalls=state["stalls"], records=records)


def safety_refusal(plugin, name, queues=False):
    """(conversation, when, False) of the safety refusal that seat's record ends on, or None; OSError
    where it cannot be read.  With `queues`, of the one its server takes a line on (`queues_on`), and, True,
    of one its goal still stands on after the turn of a line, ak's or its owner's (`goal_refused`)."""
    record = config.session_record(name) or {}
    cwd = record.get("cwd")
    main = plugin.queues_on(record) if queues else plugin.conversation(record, cwd)
    if main and plugin.safety_paused(record, cwd, main):
        return main, plugin.error_at(record, cwd, main)[1], False
    at = plugin.goal_refused(record, cwd, main) if main and queues else None
    return (main, at, True) if at else None


def refusal_left(cfg, name, harness):
    """Whether that seat's record ends on a safety refusal left to its owner (`safety_held`): the
    switch is off, or was when they were told.  Codex runs no hook where a goal begins a turn, nor
    where a turn fails, so of a goal's only the record tells."""
    with suppress(config.Error):    # mistyped is off
        if (config.continue_safety_pause(cfg)
                and (load_state()["stalls"].get(name) or {}).get("kind") != "safety"):
            return False
    with suppress(OSError):
        return bool(safety_refusal(orch.harness_plugin(harness), name))
    return False


def refused_goes_on(plugin, name, cfg=None):
    """Whether that seat's last turn is one its provider's safety check refused and ak is to go on
    with: not with the switch off, nor where its owner paused or closed the seat or stopped its
    goal."""
    with suppress(OSError, config.Error):       # unread, or the switch mistyped: off
        return bool(config.continue_safety_pause(config.load() if cfg is None else cfg)
                    and not (config.paused(name) or seat_closed_by_owner(name))
                    and safety_refusal(plugin, name)
                    and not plugin.goal_stopped(config.session_record(name) or {}))
    return False


def refused_too(plugin, name, line, cfg):
    """`line` as that seat is handed it: asking for its last turn too (`REFUSED_TOO`) where its
    provider's safety check refused that one and it is to go on.  Nothing else does once the line's
    own turn has ended: its record ends on the refusal no more.  Not on a line that itself starts
    the seat again: a command or a relaunch's own."""
    if (line not in (keystroke(plugin.name, line), marked_line(name), safety_line(name))
            and refused_goes_on(plugin, name, cfg)):
        return line + REFUSED_TOO
    return line


def safety_line(name):
    """What starts that seat again after a safety check cut its turn off, where it has no goal."""
    asked = seat_read(name).get("unasked") or owner_question(notify.last(name))
    return SAFETY_LINE + (STILL_ASKED if asked else "")


def safety_held(cfg, session, harness, state, dry_run, log):
    """Whether that seat, stopped by its provider's safety check, is left to its owner, told on a
    latch of kind `safety`, as `continue_safety_pause` is off.  The owner, 21 Dec 2026, asked
    whether off should also stop the resume ak types after such a pause: "Off stops both"."""
    if session.get("legacy") or session.get("exited"):
        return False
    name, on = session["name"], False
    with suppress(config.Error):    # mistyped is off
        on = config.continue_safety_pause(cfg)
    # its hooks' own word, which no look may have written down yet; and before its record, which has
    # a line before its hook runs
    heard = (last_look(name, harness) or {}).get("hooked_at") or 0
    entry = state["stalls"].get(name) or {}
    told = entry.get("kind") == "safety"
    try:
        with strictly(check_lines=False):
            found = None if on else safety_refusal(orch.harness_plugin(harness), name)
    except (OSError, ValueError):       # unread: what its owner was told of this turn stands
        return told and entry.get("heard") == heard
    if not found:
        if told and not dry_run:
            forget(name, acknowledge=False, notice=entry["notice"])
            sync_seen(state, load_state())
        return False
    text = (f"{name}{SAFETY_OFF} and waits for you, as Settings says; press this session's number "
            "and get it going again, or have it go on by itself (c).")
    # told of this turn, no earlier one's; no notice where a question now settled kept it out
    if told and entry.get("heard") == heard and notify.last(name):
        return True
    if dry_run:
        log(f"would notify needs: {text}")
        return True
    with state_lock():
        if name in sync_seen(state, load_state()):
            return True     # opened or renamed meanwhile: the next look tells
        now = time.time()       # not the refusal's: a notice taken back is never said again
        if notify.shaped("needs", text, session=name, event_id=f"stall:{name}:{now}") == 0:
            state["stalls"][name] = {"kind": "safety", "since": now, "told": now, "notice": text,
                                     "heard": heard}
            _write_state(state)     # replace an older told latch before the next sync
            log(f"{name}: a safety check stopped it; asked the user")
        else:
            log(f"WARN {name}: notification was not accepted; retry required")
    return True


def left_closed(cfg, name, log=None):
    """Whether that seat, its process gone, waits for its owner (`safety_held`) to open it, which gets
    it going (`orch.reopen`).  With `log` they are told, unless they paused it."""
    silent = not log or config.paused(name)
    # not `seat_model`, which names none once its model has left the list
    harness = orch.seat_harness(config.session_record(name) or {}, cfg)
    return safety_held(cfg, {"name": name}, harness, load_state(), silent,
                       (lambda _line: None) if silent else log)


def safety_continued(cfg, session, harness, dry_run, log):
    """Whether that seat, stopped by its provider's safety check, goes on through its own server
    (`Harness.continue_main`), so nothing is typed into it: what that server did not take is
    tried there again.  False where its launch takes only keys, None where no check stopped it or
    it is to stay so.  The owner, 21 Dec 2026: "I want an automatic system inside of AK, which always
    when when this happens, the sessions get continued"; and of how long: "every hour or so just
    send again".  A question the seat asked them never stopped that turn, so it holds back no try.

    Its record and its server decide, never its screen.  The seat's `safety_pause` says when ak's
    tries at this pause began and when the last one went.  A refusal later than the wait after
    that try begins a new pause, so a seat refused seconds into every turn stays in one.
    """
    try:
        if session.get("legacy") or session.get("exited") or not config.continue_safety_pause(cfg):
            return None
    except config.Error as exc:     # a mistyped switch stops no other recovery
        log(f"WARN {exc}")
        return None
    plugin = orch.harness_plugin(harness)

    def refusal(name, queues=True):
        """`safety_refusal`, or None where its owner paused or closed the seat."""
        with suppress(OSError):
            if not (config.paused(name) or seat_closed_by_owner(name)):
                return safety_refusal(plugin, name, queues=queues)
        return None

    name, now = session["name"], time.time()
    found = refusal(name)
    if not found:
        return False if refusal(name, queues=False) else None      # an older launch
    since = now
    if pause := seat_read(name).get("safety_pause"):
        due = pause["tried"] + min(GIVE_UP, max(NUDGE_EVERY, (pause["tried"] - pause["since"]) / 10))
        if found[1] is None or found[1] <= due:
            if now < due:
                return True
            since = pause["since"]
    if dry_run:
        log(f"would continue {name} through its own server: a safety check stopped it")
        return True
    with notify.session_lock(name) as held, look.aside():
        sent = plugin.continue_main(held, found[0], safety_line(held), str(uuid.uuid4()),
                                    # the seat and switch as they stand now: this pass read them earlier,
                                    # and the switch last, as the refusal can wait on the seat's server
                                    lambda: refusal(held) == found
                                    and not relaunch_first(held, safety_line(held))
                                    and config.continue_safety_pause(config.load()),
                                    deadline=time.monotonic() + SENT_WAIT, refused=True, beside=found[2])
        if sent == "unsent":
            return True
        seat_write(held, safety_pause={"since": since, "tried": now})
    log(f"{held}: a safety check stopped it; continued it through its own server"
        + (", which did not confirm it" if sent == "uncertain" else ""))
    return True


def health(cfg, state, dry_run, log, names=None):
    """One pass over the toolkit's seats: nudge the stalled ones, leave the working ones be.
    With `names`, the seat loop covers only seats so named; everything outside it runs over every
    seat, as at any pass."""
    poll_worker_token(state)   # each declared worker token, once a day: the ak screen says it
    stalls, seats = state["stalls"], orch.sessions()
    records = _health_records(dry_run)
    # The login each seat's runs wait on their owner for (`owed_login`), oldest first: the
    # harness, when it parked and what it said.  The seat that launched one has to read the
    # login it waits for even when it runs another harness itself, and the run is the whole of
    # the evidence -- `resume_waiting_login` is what asks the verb again, and what unparks it.
    parked_for = {}
    for run_dir, record in records or ():
        login = owed_login(run_dir, record)
        if not login:
            continue
        try:
            owner = transitions.launched_session(record)
        except config.Error:
            owner = None
        if owner:
            parked_for.setdefault(owner, []).append(
                (login, record.get("finished_at"), record.get("error") or ""))
    for held in parked_for.values():
        held.sort(key=lambda parked: parked[1] or 0)
    # Every harness an earlier pass recorded a `no` for, asked again every pass whether or not
    # a seat of theirs can be read this one: a login that came back has to clear itself off a
    # seat whose pane is blank, or that seat reports an expiry that ended hours ago for as
    # long as it exists.  A run parked on a login needs nobody to ask on its behalf -- being
    # parked is the whole evidence, and `resume_waiting_login` is what unparks it.
    answers = {}
    stale = {who for who, found in (state.get("auth_out") or {}).items()
             if isinstance(found, dict) and found.get("ok") is False}
    for who in sorted(stale):
        record_auth(state, who, answers=answers)
    # A failed capture or a resumable seat still owns its stop latch. A name with neither
    # a pane nor a session record is free again; tombstone it so stale saves cannot revive it.
    absent = set(stalls) - {seat["name"] for seat in seats}
    kept = (config.session_records() if dry_run else orch.records()) if absent else {}
    for gone in absent - set(kept):
        if dry_run:
            stalls.pop(gone)
        else:
            forget(gone, resolve=False, acknowledge=False)
            sync_seen(state, load_state())
    only = None if names is None else set(names)
    clients = {}
    asked = {}      # each harness's listings, which this pass asks once at most (follow_model)

    def clear_stall(who, entry):
        if entry.get("told") and not dry_run:
            forget(who, acknowledge=False, notice=entry.get("notice"))
            sync_seen(state, load_state())
        else:
            stalls.pop(who, None)       # no stall while it stands paused: play begins anew

    for session in seats:
        name = session["name"]
        if only is not None and name not in only:
            continue
        harness, provider = seat_model(cfg, name)
        if not harness:
            continue        # a seat nothing here started
        # What this seat is, and its bar, are settled last -- after the login this pass
        # found or cleared and after the stall it recorded -- and on every path out of
        # the body below, including a capture that came back blank on a closed seat.
        live = {}
        account = None
        try:
            if name in sync_seen(state, load_state()):
                continue
            dismissed = set()
            if not dry_run:
                try:
                    orch.bind_pane(session)
                    if only is None and not session.get("exited"):
                        if follow := getattr(harness_load(harness).module, "follow_live", None):
                            follow(name, clients)
                    renamed = follow_title(session, log)
                    if renamed:
                        session = dict(session, name=renamed)
                        continue    # rename moved the state this pass had read under the old name
                    sync_title(session, log)
                except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    log(f"WARN {name}: title update did not finish: {exc}")
            session = _harness_session(session)
            if not dry_run and not config.paused(name):
                dismissed = dismiss(session, harness)
            # captured, read and written down under the lock every publisher takes, so a look
            # the seat's own hook makes meanwhile lands wholly before this one or after it
            with nullcontext() if dry_run else announcing(name):
                pane = pane_text(session)
                now = time.time()
                # A capture that came back blank is no screen to read: no stall to recover
                # from, no recovery from one, and nothing below the auth block runs on it.  The
                # auth block does, because a login is not the pane's to decide any more: a seat
                # whose harness is gone still has to stop saying a login expired once it has not.
                blank = not pane.strip()
                tail = pane_tail(pane)
                # the same capture answers both questions: what this seat is doing, on the one
                # classifier every render uses, and whether it has given up on its own error.
                # The gates below read this pass's answer and never the last one's.
                live = ({} if blank or dry_run or session.get("exited")
                        else live_state(session, harness, pane=pane, cfg=cfg))
                if live:
                    _mark_stood(name, live, dismissed)
                    follow_model(cfg, name, asked)
                    harness, provider = seat_model(cfg, name)   # a harness can span providers
                ask_kept_back(name, harness, live)
            paused = config.paused(name)    # played since, it is read anew at the next look
            if not paused and safety_held(cfg, session, harness, state, dry_run, log):
                continue
            continued = safety_continued(cfg, session, harness, dry_run, log)
            # A refused seat can go on without its owner: once its record ends on a refusal no more,
            # whatever its screen shows, what asked them goes, and a later error is a stall of its
            # own. The alert says itself what it asks: a look cut short before its stall was saved,
            # a rename or a failed read can part the two. So does its row, which a blank screen
            # keeps as the last one left it.
            alert = notify.last(name) or {}
            refused = alert["text"] if alert.get("watcher") and any(
                words in alert["text"] for words in (SAFETY_REFUSAL, SAFETY_OFF)) else None
            stalled = refused or stalls.get(name, {}).get("signature") == SAFETY_REFUSAL
            error = None
            if stalled or blank and seat_read(name).get("stall") == SAFETY_REFUSAL:
                # in this order, as in `safety_held`: its record has a line before its hook runs
                heard = (last_look(name, harness) or {}).get("hooked_at") or 0
                error = recorded_error(harness, name)
            if (error == SAFETY_REFUSAL and not dry_run
                    and stalls.get(name, {}).get("heard", heard) < heard):
                with state_lock():      # a turn since they were asked was refused too: still asked
                    if name in sync_seen(state, load_state()):
                        continue
                    stalls[name]["heard"] = heard
                    _write_state(state)
            if error not in (None, SAFETY_REFUSAL):
                if stalled:
                    if dry_run:
                        stalls.pop(name, None)
                    else:
                        forget(name, acknowledge=False, notice=refused)
                        sync_seen(state, load_state())
                    log(f"{name}: moving again")
                if not dry_run:
                    with announcing(name):
                        if seat_read(name).get("stall") == SAFETY_REFUSAL:
                            seat_write(name, stall=stall_mark(harness, pane, name, lambda _: None))
            if paused or config.paused(name):
                clear_stall(name, stalls.get(name, {}))
                continue
            at_prompt = (live or seat_read(name)).get("state") == "at_prompt"
            # Whether a login is expired is the `auth` verb's answer and never the pane's: a
            # pane showing that harness's own logout words is a trigger, and makes the verb
            # run again this pass rather than deciding anything itself.  That is the whole of
            # it -- the pane used to say `needs login` and `moving again` in turn all night,
            # once a minute, while the token stayed just as expired as it was.
            #
            # Two reasons to ask, then: a pane showing those words, and a seat already
            # carrying a login latch.  The second is what lets one an older watch.json wrote
            # -- back when the pane raised it, so there is no answer on record for it -- be
            # answered at all: without it the verb is never asked, the latch never clears,
            # and that seat keeps a card up and stays out of every recovery path for ever.
            # A login its provider lists no more was signed out on purpose (menu._signed_out):
            # nobody is asked to log into it, nor are its words the harness's, as seat_account
            # moves the seat off it.
            login = (config.session_records().get(name) or {}).get("account") or config.DEFAULT_ACCOUNT
            listed, several = config.lists(cfg, provider, login), several_logins(cfg, provider)
            signature = None if blank or not listed else auth_expired_on(harness, tail, name)
            if not several and (signature or stalls.get(name, {}).get("kind") == "auth"):
                record_auth(state, harness, fresh=bool(signature), now=now, answers=answers)
            # And which login is out for this seat: its own harness, as the verb answered it,
            # else the one a run of its own parked on -- the same ladder `session_state`
            # climbs, so the card the tick sends and the word the row shows can never name
            # different harnesses.
            out = None if several else logged_out(harness, state.get("auth_out"))
            blocked, since, why = ((harness, out["at"], out["why"]) if out else
                                   (parked_for.get(name) or [(None, None, "")])[0])
            evidence = "verb" if out else "run"
            if not blank and not dry_run and not session.get("exited"):
                if notify.progress(name, lambda: progress_output(harness, pane_text(session)),
                                   harness):
                    forget(name, acknowledge=False)
                    sync_seen(state, load_state())
            entry = stalls.get(name, {})
            if blocked and listed:
                with nullcontext() if dry_run else state_lock():
                    if name in sync_seen(state, load_state()):
                        continue
                    entry = stalls.get(name, {})
                    if entry.get("kind") != "auth" or entry.get("harness") != blocked:
                        entry = stalls[name] = {"kind": "auth", "harness": blocked,
                                                "since": since or now}
                    # what raised it, because what may retract it differs: see below
                    entry["evidence"] = evidence
                    entry["signature"] = signature or why
                    if not blank:
                        entry["pane"] = pane   # a blank capture replaces no screen it kept
                    if entry.get("told"):
                        continue
                    title, _, _ = auth_expiry(blocked)
                    text = login_notice(name, blocked)
                    entry["notice"] = text
                    if dry_run:
                        log(f"would notify needs: {text}")
                    elif notify.shaped("needs", text, session=name,
                                       event_id=f"auth:{name}:{blocked}:{entry['since']}") == 0:
                        entry["told"] = now
                        log(f"{name}: {title or blocked} needs login; asked the user")
                    else:
                        log(f"WARN {name}: notification was not accepted; retry required")
                    if not dry_run:
                        _write_state(state)  # replace an older capacity stop latch before the next sync
                continue        # auth never reaches the capacity/resume path, even on delivery failure
            if entry.get("kind") == "auth" and listed:
                latched = entry.get("harness") or harness
                # A non-answer is not a yes: a latch a verb raised stands until that verb
                # says otherwise, so an adapter that is briefly unrunnable retracts nothing.
                # A latch a run raised has already had its answer -- nothing of this seat's
                # waits on that login any more (`owed_login`), which is the only thing that
                # was ever claimed.
                if (entry.get("evidence") != "run" and not several
                        and not logged_in(latched, state.get("auth_out"))):
                    continue
                # every login this seat was blocked on passes again: the episode is over
                if dry_run:
                    stalls.pop(name)
                else:
                    forget(name, acknowledge=False, notice=entry.get("notice", ""))
                    sync_seen(state, load_state())
                log(f"{name}: {entry.get('harness') or harness} can authenticate again; "
                    "cleared needs login")
                entry = {}
            # What ak gave up on is over with a later turn: an error of that one is a stall of its own.
            if not dry_run and turned_since(harness, name, alert, entry,
                                                standing(name, seat_read(name).get("usage_refusal"))):
                forget(name, acknowledge=False, notice=alert["text"] if alert and gave_up(alert) else "")
                sync_seen(state, load_state())
                log(f"{name}: moving again")
                entry = {}
            # Account recovery, like other capacity recovery, leaves closed seats alone.
            account = seat_account(cfg, session, harness, provider, pane, dry_run, log)
            if account == "paused":
                clear_stall(name, entry)
            if account:
                continue
            if blank:
                continue        # no screen: nothing below this can be decided on one
            if entry.get("kind") == "quiet" and (entry.get("pane") != pane or
                    session.get("legacy") or session.get("exited")
                    or not stuck_on(harness, tail, name)):
                if entry.get("told") and not dry_run:
                    forget(name, acknowledge=False, notice=entry.get("notice", stuck_notice(name, harness)))
                    sync_seen(state, load_state())  # a stale save must not restore the quiet latch
                else:
                    stalls.pop(name, None)
                entry = {}
            if session.get("legacy") or session.get("exited"):
                continue        # auth is read-only on these seats; no catch-all or capacity recovery
            notice = notify.last(name)
            if holds_typing(name) and continued is None:
                stop_nudge(session, harness, pane, notice, records, dry_run, log)   # its words
                continue        # an unanswered owner decision is never a reason to type a resume
            if entry.get("told"):
                continue
            # Its harness's own login words, that login asked this pass and passing: a login that
            # failed and came back is a passing error, typed past once while the words stand,
            # however the screen around them is redrawn.
            if signature and (orch.harness_plugin(harness).seat_auth(login, provider)[0] is True if several
                              else logged_in(harness, state.get("auth_out"))):
                if entry.get("kind") != "login":
                    entry = stalls[name] = {"kind": "login", "signature": signature, "since": now}
                if continued or entry.get("nudged_at") or now - entry["since"] < STALL_WAIT:
                    continue
                with nullcontext() if dry_run else state_lock():
                    if (name in sync_seen(state, load_state()) or not _same_pane(session) or
                            stalls.get(name, {}).get("told") or pane_text(session) != pane):
                        continue
                    keys = keystroke(harness, tail)
                    if dry_run:
                        log(f"would resume {name}, stopped on {signature!r}, with {keys!r}")
                    elif type_into(session, keys, log):
                        entry["nudged_at"] = time.time()
                        log(f"{name}: {harness} can authenticate again; typed {keys!r}")
                continue
            # Suspected auth takes the quiet escalation path even when `API Error` coexists.
            # Only verified auth messages get an immediate needs-login notice, but neither
            # known nor unknown logout wording can receive a capacity nudge.
            mark = stall_mark(harness, pane, name, log)
            if not mark:
                if entry.get("signature"):
                    log(f"{name}: moving again")
                if not stuck_on(harness, tail, name):
                    stalls.pop(name, None)
                    if not continued:
                        stop_nudge(session, harness, pane, notice, records, dry_run, log)
                    continue
                if entry.get("pane") != pane:
                    entry = stalls[name] = {"kind": "quiet", "pane": pane, "since": now}
                if now - entry["since"] >= GIVE_UP:
                    with nullcontext() if dry_run else state_lock():
                        if (not _same_pane(session) or pane_text(session) != pane
                                or name in sync_seen(state, load_state()) or stalls.get(name, {}).get("told")):
                            continue
                        recorded = recorded_error(harness, name)
                        if recorded is not None and not _stuck_text(recorded):
                            continue
                        text = stuck_notice(name, harness)
                        if at_prompt and not recorded:
                            # nothing is running and the user has opened this seat since: it is
                            # sitting at its own prompt, which is not a seat stuck on anything;
                            # a recorded turn failure is explicit, so an idle prompt never hides it
                            if not dry_run:
                                entry["told"] = now
                            log(f"{name}: no progress for an hour, but sitting at its own prompt; "
                                "the user is not asked")
                        elif dry_run:
                            log(f"would notify needs: {text}")
                        elif tell_stall(name, entry, text, log):
                            entry["told"], entry["notice"] = now, text
                            _write_state(state)     # its row is drawn before this pass has ended, too
                            log(f"{name}: no progress for an hour; asked the user")
                continue
            if done_unprompted(name, records, cfg=cfg, harness=harness, found=live):
                continue
            if entry.get("kind"):
                stalls.pop(name)    # a quiet or login episode is over; this stall is a new one
            entry = stalls.setdefault(name, {"since": now})
            observe(entry, pane, harness, now, name)
            entry["signature"] = mark
            quiet = now - max(entry["stall_at"], entry["changed_at"])
            quota = failed_on(harness, content_lines(harness, tail), name)[0] in (SPENT, LIMITED)
            if not quota:
                for key in ("resets_at", "status", "reset_nudged_at"):
                    entry.pop(key, None)
            if quiet < STALL_WAIT and now - entry["since"] < GIVE_UP:
                log(f"{name}: {mark} for {orch.span(quiet)}; nothing is typed until it has stood "
                    f"for {STALL_WAIT // 60} minutes")
                continue
            keys = keystroke(harness, tail)
            if continued is False and keys == CONTINUE_LINE:
                keys = safety_line(name)
            ends = entry.get("resets_at")
            throttled = (now - entry.get("nudged_at", 0) < NUDGE_EVERY or
                         bool(entry.get("reset_nudged_at")))
            # Read meters only for a possible nudge. A known window is already a decision:
            # wait on the persisted deadline, then resume once, without flushing usage every tick.
            if quota and not dry_run and ends is None and not throttled:
                ends = window_ends(cfg, provider, name)
                if ends and ends > now:
                    entry["resets_at"] = ends
            now = time.time()
            ends = entry.get("resets_at")
            if quota and ends and ends > now:
                entry["status"] = f"waiting until {time.strftime('%Y-%m-%d %H:%M', time.localtime(ends))}"
                log(f"{name}: {mark}; {entry['status']}")
                continue
            after_reset = quota and ends is not None and ends <= now
            # Re-read the lifecycle generation and pane after potentially slow meter I/O.
            # The same lock keeps a resolved stall from being recreated by a stale tick.
            with nullcontext() if dry_run else state_lock():
                if not _same_pane(session) or holds_typing(name) and continued is None:
                    continue    # a question may have arrived during slow meter I/O
                current = pane_text(session)
                # last: its owner may have typed past the alert of another error meanwhile
                if name in sync_seen(state, load_state()) or stalls.get(name, {}).get("told"):
                    continue
                if observe(entry, current, harness, time.time(), name):
                    continue
                now = time.time()
                stood = now - entry["since"]
                if stood >= GIVE_UP and not after_reset:
                    # asked at its prompt too: an error that ends a turn leaves the harness at
                    # its composer, which says nothing of anyone having opened the seat
                    text = (f"{name} is stalled on {mark} for an hour and typing has not moved it; "
                            "open the host, press this session's number, and get it going again.")
                    if dry_run:
                        log(f"would notify needs: {text}")
                    else:
                        if not tell_stall(name, entry, text, log):
                            continue
                        entry["told"] = now
                        if mark == SAFETY_REFUSAL:      # the one told error a later look takes back
                            entry["heard"] = _stamp(live.get("hooked_at")) or 0
                        _write_state(state)     # its row is drawn before this pass has ended, too
                    log(f"{name}: stalled on {mark} for {orch.span(stood)}; asked the user")
                    continue
                if (quiet < STALL_WAIT or continued or (entry.get("reset_nudged_at") and not after_reset) or
                        now - entry.get("nudged_at", 0) < NUDGE_EVERY):
                    continue
                if dry_run:
                    note = f" once the {provider} window has passed" if quota else ""
                    log(f"would resume {name}, stalled on {mark}, with {keys!r}{note}")
                # asked again as it goes in: its owner may have stopped it since, or been asked
                elif type_into(session, keys, log, lambda held: continued is False and not (
                        refused_goes_on(orch.harness_plugin(harness), held)
                        and keys in (keystroke(harness, tail), safety_line(held))),
                        asked=continued is False):
                    entry["nudged_at"] = time.time()
                    if after_reset:
                        entry.update(since=now, reset_nudged_at=ends)
                        entry.pop("resets_at", None)
                        entry.pop("status", None)
                    log(f"{name}: stalled on {mark} for {orch.span(stood)}; typed {keys!r}")


        finally:
            if not dry_run:
                # decided on the seat's record as it stands under the lock, not on `live`: the
                # pass wrote its own look there, and a look the seat's own hook has published
                # since is newer. A prompt sent in place changed the pane after that look.
                _announce_health(session, cfg, state, records, harness, look=account == "continued")


# --- silent runs: the tick recovers what the loop cannot --------------------
# A run that stood still for 18 hours is the shape this closes: its done-when gate deadlocked
# on its own background child, `run_done_when` has no limit, and `ak run` sat in round 1 until
# a person killed it. Limits inside the loop are the braces; this is the belt under them: the
# host's tick watches every run from outside and recovers a silent one whatever the loop is
# doing, so no single bug can halt the work again. Every rung is logged in the run's own
# log.txt and kept in its run.json `stalls` (time, round, step, action). The pass is bounded
# and never waits on a run: /proc reads have no subprocess to hang, TERM gives way to KILL
# after STALL_KILL_WAIT, resume is a detached Popen with no wait, typing and the one card
# carry their own timeouts -- and a pass that dies leaves the next one to act.
STALL_KILL_WAIT = 20      # TERM, then KILL after this many seconds; the next tick finishes


def stall_clock(run_dir, state):
    """When this run's silence began: its newest write, the thaw that restarted the clock, or
    the end of the transient wait its loop is sleeping out.

    A freeze stops every write a run could make, so the silence under one is the host's and
    not the run's; the clock starts again where the freeze was lifted, never where it began.
    A transient wait is the loop's own -- up to an hour at a time, on a provider that is down,
    writing nothing -- so the clock starts where that wait ends (`loop_wait`). A live loop
    waiting for another delivery's repository lock is silent for as long as that takes, so its
    clock starts now, every tick, until the wait is over.
    """
    until = loop_wait(state)
    if until == math.inf:
        return time.time()
    return max(run_last_write(run_dir), state.get("thawed_at") or 0, until)


def loop_wait(state):
    """Until when this run's own loop waits, else 0: the end of the transient wait it is
    sleeping out (`turns.transient_wait`), or `math.inf` while it waits for another delivery's
    repository lock.  Only the loop that recorded the wait is owed it: a resume after its death
    is a new loop, and its silence is its own."""
    delivery_wait = state.get("delivery_wait")
    if (delivery_wait and delivery_wait == state.get("pid") and state.get("state") == "running"
            and run_record.process_active(state)):
        return math.inf
    wait = state.get("transient_wait")
    return (wait.get("until") or 0) if (isinstance(wait, dict)
                                        and wait.get("pid") == state.get("pid")) else 0


def note_freeze(run_dir, frozen, now):
    """Pause this run's stall clock while the host holds it, and restart it at the thaw.

    Said once per run, in the run's own log, and to nobody else: a frozen host is the owner's
    own doing and a run waiting one out is neither stalled nor anything to be told about.
    Read again under the record's lock, so two ticks over one frozen run say it once between
    them, and neither writes over a run that has moved on.
    """
    with run_record.record(run_dir) as state:
        if state.get("state") != "running":
            return
        if frozen:
            if state.get("frozen_since"):
                return
            state["frozen_since"] = now
            stamp = time.strftime("%H:%M:%S", time.localtime(now))
            with (run_dir / "log.txt").open("a") as fh:
                fh.write(f"[{stamp}] host frozen since {stamp}; stall clock paused\n")
        else:
            state.pop("frozen_since", None)
            state["thawed_at"] = now


def run_last_write(run_dir, skip=(".lock", ".tmp")):
    """The newest write under the run directory: the run's last sign of life.  Locks and temp
    files are the tick's own bookkeeping, not the run's life; `skip` names what is not counted.
    A link counts as written when it was made: a box's copy of /run links to the host's own
    files, whose writes were never the run's."""
    latest = 0.0
    try:
        for root, dirs, files in os.walk(run_dir):
            # A display writer can outlive the worker, or leave its report behind on death.
            if root == os.fspath(run_dir):
                dirs[:] = [name for name in dirs if not activity.report_folder(name)]
            for name in files:
                if name.endswith(skip):
                    continue
                try:
                    stamp = Path(root, name).lstat().st_mtime
                except OSError:
                    continue
                if stamp > latest:
                    latest = stamp
    except OSError:
        pass
    return latest


def _proc_table():
    """{pid: (ppid, state, cmdline)} from /proc; unavailable rows are skipped, never fatal."""
    table = {}
    try:
        pids = [entry for entry in os.listdir("/proc") if entry.isdigit()]
    except OSError:
        return table
    for entry in pids:
        pid = int(entry)
        stat = host.proc_stat(pid)
        if stat is None:
            continue
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
            args = [part for part in raw.split("\0") if part]
        except OSError:
            args = []
        table[pid] = (stat.ppid, stat.state, args)
    return table


def loop_children(pid):
    """The direct children of that pid as [(child pid, argv)]; [] where none can be read."""
    if not isinstance(pid, int) or pid <= 0:
        return []
    table = _proc_table()
    return [(child, args) for child, (ppid, _, args) in table.items() if ppid == pid]


def descendants(pid):
    """That pid and every process below it, children first; never the watcher's own tree."""
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return []
    table = _proc_table()
    if pid not in table:
        return []
    found, stack = [], [pid]
    while stack:
        current = stack.pop()
        if current in found or current == os.getpid():
            continue
        found.append(current)
        for child, (ppid, _, _) in table.items():
            if ppid == current and child not in found:
                stack.append(child)
    return found


def _gone(pid):
    """True where that pid no longer runs anything killable: gone, or a zombie reaped by init."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    except OSError:
        return False
    stat = host.proc_stat(pid)
    return stat is not None and stat.exited


def kill_tree(pid, log=lambda _: None):
    """Stop that process tree: TERM to all of it, then KILL after STALL_KILL_WAIT.

    Bounded: polls at most STALL_KILL_WAIT for TERM, then briefly for KILL, and returns
    whether nothing killable is left -- a pass that dies leaves the next one to act.
    """
    tree = [p for p in descendants(pid) if p != os.getpid()]
    if not tree:
        return True
    for member in tree:
        try:
            os.kill(member, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + STALL_KILL_WAIT
    while time.monotonic() < deadline:
        if all(_gone(member) for member in tree):
            return True
        time.sleep(0.5)
    for member in tree:
        if not _gone(member):
            try:
                os.kill(member, signal.SIGKILL)
            except OSError:
                pass
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if all(_gone(member) for member in tree):
            return True
        time.sleep(0.2)
    left = [member for member in tree if not _gone(member)]
    if left:
        log(f"WARN {pid}: still alive after KILL: {left[:5]}; the next tick acts again")
    return not left


def stop_run_scope(state, log=lambda _: None):
    """Stop a run's scope, then whatever it missed by marker; old receipts keep tree cleanup."""
    scope = state.get("scope") if isinstance(state, dict) else None
    run_id = state.get("run_id") if isinstance(state, dict) else None
    stopped = bool(scope) and orch.stop_scope(scope, log)
    if run_id:
        worker.kill_marked(worker.run_marker(run_id), log=log)
    return stopped


def is_worker_cmd(args, cfg=None):
    """Is that direct child a worker turn (its harness's adapter) rather than the done-when gate?

    Only argv[0] -- the executable itself -- is read, never the command's text: a gate
    grepping its own logs or a test file named after a role must not read as a worker.
    The adapter script lives in an `adapters` directory and carries its harness's name,
    which config.toml supplies, so no harness is named here.
    """
    if not args:
        return False
    first = Path(str(args[0]))
    if first.parent.name.lower() == "adapters":
        return True
    name = first.name.lower()
    if not name or name in ("bash", "sh", "sleep", "flock", "env", "python3", "python"):
        return False
    if cfg is not None:
        try:
            harnesses = [entry.get("harness") for entry in cfg.get("models", {}).values()
                         if isinstance(entry, dict)]
        except AttributeError:
            harnesses = []
        return any(isinstance(harness, str) and harness and harness.lower() in name
                   for harness in harnesses)
    return False


def step_for_run(run_dir, state, pid, cfg=None):
    """(kind, step, child, argv) off the loop's own process tree.

    `worker` is an executor turn, `reviewer` a reviewer turn -- the loop records the step before
    either, so no path a turn is handed reads as its role -- and `done-when` the gate; `none`
    means the loop has no child.  A turn and a gate alike run in a box, and a turn on another
    machine over ssh, so each is told by what those run (`box.inside`, `machine_turn.inside`).
    """
    children = loop_children(pid)
    if not children:
        return "none", "no child", None, []
    child, args = sorted(children, key=lambda pair: pair[0])[0]
    command = machine_turn.inside(box.inside(args))
    if is_worker_cmd(command, cfg):
        if state.get("step") == "reviewer":
            return "reviewer", f"reviewer: {state.get('reviewer') or 'reviewer'}", child, args
        return "worker", f"worker: {state.get('executor') or 'worker'}", child, args
    if len(command) >= 3 and Path(command[0]).name == "bash" and command[1] == "-c":
        cmd = command[2].strip()
    else:
        cmd = " ".join(command).strip() or "(unknown command)"
    return "done-when", f"done-when: {cmd[:200]}", child, args


def stall_allowance(state, kind, minutes):
    """Let the inner watchdog finish killing and recording before the tick intervenes.

    Its last observation can lag a write by one poll, and TERM cleanup takes
    KILL_GRACE. One more poll leaves room to record the stopped line. This margin
    applies even when the child just exited: a childless loop may still be logging.
    """
    cleanup = worker.KILL_GRACE + 2 * worker.ACTIVITY_POLL
    return state.get("silence_minutes", minutes) + cleanup / 60


def stall_line(minutes, rnd, step):
    return f"stall: no output for {minutes} min in round {rnd} ({step})"


def launch_resume(run_id, log=lambda _: None, verb="resume"):
    """`ak run resume <id>` in the background: detached, never waited on; its pid, or False.

    Into agentkit's slice, where every other agent process runs: a tick from cron would
    otherwise leave its resumes in the system's own cgroup, outside every limit the host has
    for the work.  `verb` starts `ak run merge <id>` the same way, for a job whose task's
    delivery is retried in the task's own scope rather than in the job's.  A record it cannot
    read starts nothing; one it cannot read once the child is started keeps that launch.
    """
    run_dir = config.RUNS / run_id
    from . import run as run_mod
    with run_record.recovery_lock(run_dir):
        receipt = run_record.read_state(run_dir)
        if receipt is None:
            log(f"WARN could not {verb} {run_id}: run.json cannot be read")
            return False
        if receipt.get("state") == "stopped":
            return False
        unit = f"agentkit-run-{run_id}"
        if (receipt.get("scope") and str(receipt["scope"]) != "none"
                and not str(receipt["scope"]).startswith("none (")):
            try:
                unit = orch.next_scope_unit(unit)
            except OSError as exc:
                log(f"WARN could not choose a scope for {run_id}: {exc}")
                return False
        placement = {}
        try:
            cap, properties = run_mod.run_scope_limits()
            # kept past a death: the reaper reads there whether the memory cap ended it, then stops it
            pid = orch.start_in_slice(
                [sys.executable, str(config.REPO / "bin" / "ak"), "run", verb, run_id],
                unit,
                {**gitcall.handoff_env(), "AK_RUN_DEPTH": str(receipt.get("run_depth", 0))},
                run_dir / "log.txt", log, target_slice=orch.run_slice_name(),
                properties=properties,
                nice=True, placement=placement, ends=False)
        except OSError as exc:
            log(f"WARN could not {verb} {run_id}: {exc}")
            return False
        try:
            with run_record.record(run_dir) as state:
                state["scope"] = placement.get("scope")
                if placement.get("scope_reason"):
                    state["scope_reason"] = placement["scope_reason"]
                else:
                    state.pop("scope_reason", None)
                run_mod.remember_memory_cap(state, placement, cap)
        except run_record.Unreadable as exc:
            # the child owns the run now and its caller waits on it: only the scope goes unsaid
            log(f"WARN {run_id} was started, but its scope is not recorded: {exc}")
    return pid


def tell_parked(run_id, step, seat, log):
    """Tell the launching seat once, or send the one Discord card the rules allow; a run
    launched from no seat is one nothing else can move, so its owner is paged, the card's
    title naming how to resume it.

    True once the notice is delivered -- typed into a live seat, or accepted as a card.
    A refused card stays pending in `stalled_notified` and is retried on a later tick.
    """
    line = f"run {run_id} stalled three times at {step}; parked: ak run resume {run_id}"
    if seat:
        if config.paused(seat):
            return False    # the seat's to hear once it plays, and nobody's meanwhile
        try:
            alive = handback.launcher_watched(seat)
        except (config.Error, OSError):
            alive = False
        if alive:
            found = _harness_session(orch.find(seat) or {"name": seat})
            try:
                run_dir = config.RUNS / run_id
                line = handback.seat_notice(
                    line, run_record.read_state(run_dir) or {}, run_dir,
                    f"run {run_id} stalled three times; parked.",
                    f"Resume: ak run resume {run_id}.")
                told = type_into(found, line, log)
                harness = orch.seat_plugin(config.session_record(found["name"]) or {}).name
                if (told or marked_line(found["name"]) or told is None and (
                        _main_route(found["name"], None)[1]
                        or _beside(harness, pane_text(found)) and seat_editor(found))):
                    return bool(told)   # not yet: the seat takes it on a later tick
            except (config.Error, OSError):
                pass
        if config.paused(seat):
            return False
    event_id = f"stalled:{run_id}:{step}"[:200]
    if (notify.shaped("needs", line, session=seat, event_id=event_id) if seat
            else notify.page(event_id, f"ak run resume {run_id}", line)) == 0:
        return True
    log(f"WARN {run_id}: parking notice was not accepted; it stays pending for a later tick")
    return False


def note_stall(run_dir, state, entry, line):
    """Record one rung on the `record` the ladder holds: the entry first, then the log line, so
    the entry's time -- read back off the finished writes -- marks when the handling landed,
    not when it started."""
    state["stalls"] = [*(state.get("stalls") or []), entry]
    state.flush()
    with (run_dir / "log.txt").open("a") as fh:
        fh.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    # the entry is the record's own, so the block's exit writes its time
    entry["time"] = run_last_write(run_dir) or entry["time"]


def _resume_ordered(state, now):
    """True while a resume this tick ordered is still the one to adopt the record."""
    at = state.get("stall_resume_at")
    return run_record.finite_number(at) and 0 <= now - at < handback.STALL_RESUME_GRACE


def _backoff_until(deaths):
    for death in reversed(deaths):
        if not isinstance(death, dict) or death.get("restart"):
            continue    # a restart's resume holds no death back (`transitions.restart_ended`)
        at = death.get("resumed_at")
        if run_record.finite_number(at):
            return at + DEAD_BACKOFF
    return 0


def _ended(deaths):
    """What ended the loop whose ending is the last of `deaths`, in the words of its resume."""
    return "the host restarted" if deaths[-1].get("restart") else "loop died"


def _dead_where(state, run_dir):
    """The role and round a dead loop was in, for the resume log line."""
    if state.get("state") == "queued" and state.get("slot_waiting"):
        role = "slot wait"
    else:
        role = state.get("step") or "executor"
    rnd = staffing.started_round(run_dir, state)
    return role, rnd if rnd else 1


def _dead_plan(state, run_dir, now):
    """What the dead-loop pass makes of a run's record: (action, deaths, reason).

    `skip` is a run nothing here is for: a state that ends it or waits (`run_record.ENDED`,
    `run_record.GOING`), an interruption a person was told about, a loop parked, a launch
    inside its grace, a resume already ordered, a process of it running.  A slot or a suite
    turn is waited out by the run's own process, and a process of it may outlive its loop
    (`_run_working`).  `wait-quiet` is a death waiting out its backoff, nothing to do until
    then.  `wait` records a death and holds for the backoff. `park` is the third death inside
    an hour. `resume` continues now, as it does every loop a restart of the host ended
    (`transitions.restart_ended`), and `resume-open` a death a look recorded first.
    """
    status = state.get("state")
    if status not in (*run_record.ACTIVE, "interrupted"):
        return "skip", [], ""
    if status == "interrupted" and not transitions.loop_death(state):
        # An interruption with no death of its loop recorded on it is not this pass's: a
        # failed launch, a worktree that went, an older record a person was told
        # about. Only a loop whose death was noticed -- here, or by the reap that
        # got to it first -- is one the tick carries on.
        return "skip", [], ""
    holding = state.get("resume_after")
    if run_record.finite_number(holding) and now < holding:
        return "wait-quiet", [], ""     # the hold is the record's, as reap reads it
    if (transitions.dead_parked(state) or handback.launch_grace(state, now)
            or run_record.process_active(state) or _run_working(run_dir)):
        return "skip", [], ""
    pid = state.get("pid")
    raw_deaths = state.get("deaths")
    deaths = [death for death in raw_deaths if isinstance(death, dict)] if isinstance(raw_deaths, list) else []
    # A resume already ordered — by this pass or by the stall ladder — adopts the
    # record itself. Noticing the same dead pid again would launch a second loop.
    if _resume_ordered(state, now):
        return "skip", deaths, ""
    ending = transitions.loop_death(state)    # the last entry, where it is this loop's ending
    reaped = bool(ending) and not ending.get("parked") and not ending.get("resumed_at")
    noticed = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    reason = (ending.get("reason") or "") if reaped else f"loop process {pid} gone, noticed {noticed}"
    entry = {"at": now, "pid": pid, "reason": reason}
    if transitions.restart_ended(state):
        if reaped:
            return "resume-open", deaths, reason
        return "resume", [*deaths, {**entry, "restart": True}], reason
    own = [death for death in deaths if not death.get("restart")]     # the run's own deaths
    # The hour runs to the death being judged, not to the tick judging it: a tick that gets
    # to a recorded death late must not age the first of three out of the window.
    upto = ending.get("at") if reaped else now
    if not run_record.finite_number(upto):
        upto = now
    recent = [death for death in own
              if run_record.finite_number(death.get("at")) and upto - death["at"] < DEAD_WINDOW]
    if reaped:
        # A reap noticed this death first and recorded it, so it is already among the recent:
        # the third inside the hour parks whoever noticed it.
        if len(recent) >= 3:
            return "park", [*deaths[:-1], {**ending, "parked": True}], reason
        if now < _backoff_until(deaths):
            return "wait-quiet", deaths, reason
        return "resume-open", deaths, reason
    if len(recent) >= 2:
        return "park", [*deaths, {**entry, "parked": True}], reason
    deaths = [*deaths, entry]
    previous = own[-1].get("resumed_at") if own else None
    if run_record.finite_number(previous) and now - previous < DEAD_BACKOFF:
        return "wait", deaths, reason
    return "resume", deaths, reason


def _note_run(run_dir, line):
    try:
        with (run_dir / "log.txt").open("a") as fh:
            fh.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def _hold_live(state, deaths):
    """Record the death and keep the record live, exactly as this pass found it.

    A death the tick answers itself -- now, or after its backoff -- is not one a person
    revives: the reason is kept with the death, the seat goes on reading `working`, and no
    recovery card is sent for it. Any interruption stamp a reap left in between comes off
    with it, because a run about to go on is not interrupted work. A queued slot keeps its
    original `queued_at`.
    """
    state["state"] = "queued" if state.get("slot_waiting") else "running"
    for key in ("recovery_pending", "recovery_notified", "interrupted_at",
                "interruption_reason"):
        state.pop(key, None)
    state["deaths"] = deaths
    return state


def _arm_resume(state, deaths, now, role):
    """Hold the record live and stamp the order the resume this tick starts adopts it by.

    `stall_resume_at` is the order reap already understands, so the dead pid is not
    notified while its resume is on the way.
    """
    _hold_live(state, deaths)
    state.pop("resume_after", None)     # whatever backoff there was is over
    state["stall_resume_at"] = now
    state["resume_notice"] = {"at": now, "role": role, "restarted": False}
    return state


def dead_loop(state, run_dir, now):
    """What the dead-loop pass acts on in a run's record this tick, the one reading of whether
    its loop is lost (`runs_health`): `_dead_plan`'s (action, deaths, reason), or None where
    nothing here is for the run or its death waits out its backoff."""
    plan = _dead_plan(state, run_dir, now)
    return None if plan[0] in ("skip", "wait-quiet") else plan


def comes_back(state, run_dir, now):
    """Whether the dead-loop pass brings that run's lost loop back, now or once its ten quiet
    minutes are out (`_dead_plan`), and leaves it to nobody (`_left`).  A seat resting on the
    run waits for it as for one whose loop runs (`stop.recorded_ending`), whether the tick's
    seats read it before this pass or after; a loop the pass parks or leaves is the seat's."""
    return (_dead_plan(state, run_dir, now)[0] in ("wait", "wait-quiet", "resume", "resume-open")
            and not _left(state))


def _left(state):
    """Why the dead-loop pass leaves that run's lost loop to another, else None: `cap`, a scope
    the kernel ended on its own memory cap, a `fail` for reap to conclude with the cap in the
    reason, as resuming a leak repeats it; `unplaced`, a launch that died before its workspace
    was allocated, reap's to hand back -- a slot wait has none by nature, and resuming one is
    resuming the wait itself; `gone`, a workspace that went, an explicit resume's."""
    if handback.memory_cap_reason(state):
        return "cap"
    wt = state.get("worktree")
    if not wt:
        return None if state.get("state") == "queued" and state.get("slot_waiting") else "unplaced"
    return None if Path(wt).is_dir() else "gone"


def _run_working(run_dir):
    """Whether a process of the run outlives its recorded loop: a worker carrying its marker --
    this process or an ancestor too, as when that worker calls `ak doctor` -- or an `ak run
    resume` of it that has not recorded its pid yet (`resumes`), which a second resume would
    race."""
    processes = {pid: args for pid, (_, status, args) in _proc_table().items()
                 if status not in ("Z", "X")}
    if any(pid in processes for pid in worker.run_pids(str(run_dir))):
        return True
    # One under another checkout that does not write the log only follows the run from a
    # terminal: counted, it would keep the tick from resuming the loop it waits on.
    return any(writes or ak == str(config.REPO / "bin/ak")
               for ak, writes in resumes(run_dir, processes).values())


def resumes(run_dir, processes=None):
    """{pid: (its ak, whether it writes the run's log)} of the live `ak run resume` processes of
    the run, under any ak checkout, as one enters its run's own version (`versions.dispatch`).  One
    started in the background writes the log; a terminal's starts the run there, then only
    follows it (`run.foreground_cli`).  `processes`: {pid: argv} of the live ones."""
    from . import run as run_mod
    if processes is None:
        processes = {pid: args for pid, (_, status, args) in _proc_table().items()
                     if status not in ("Z", "X")}
    found = {}
    for pid, args in processes.items():
        # The env python3 shebang leaves "python3" as argv[0].
        args = args[1:] if args[:1] in ([sys.executable], ["python3"]) else args
        parsed = (args[1:3] == ["run", "resume"] and Path(args[0]).parts[-2:] == ("bin", "ak")
                  and run_mod.resume_args(args[3:]))
        if parsed and parsed[0] == run_dir.name:
            try:
                found[pid] = args[0], os.path.samefile(f"/proc/{pid}/fd/1", run_dir / "log.txt")
            except OSError:
                found[pid] = args[0], False
    return found


def resume_dead_loops(cfg=None, dry_run=False, log=print, now=None):
    """Resume a run whose loop is gone, in this tick, without a card.

    A `running` loop, or a queued launch past its grace, whose process is gone and
    that nobody stopped with `ak run stop`, continues where it stopped. The first
    death resumes at once. A death within ten minutes of that resume waits out the
    ten minutes. A third death inside an hour parks the run and the existing
    recovery notice speaks once. A launch still inside its grace, and a loop the
    stall ladder already ordered resumed, are left alone. A missing worktree is one
    WARN and an explicit resume.

    The seat stays `working`: the record is not left `interrupted` for the deaths
    this pass resumes, so no per-run card is sent for them.
    """
    now = time.time() if now is None else now
    for run_dir, state in run_record.matching(run_record.not_ended):
        try:
            plan = dead_loop(state, run_dir, now)
            if not plan:
                continue
            if dry_run:
                left = _left(state)
                role, rnd = _dead_where(state, run_dir)
                action, deaths, reason = plan
                if left:
                    if left == "gone" and not state.get("dead_worktree_warned"):
                        log(f"would leave {run_dir.name} alone: "
                            f"worktree {state['worktree']} is gone")
                elif action == "park":
                    log(f"would park {run_dir.name}: loop died ({reason})")
                elif action in ("resume", "resume-open"):
                    log(f"would resume {run_dir.name}: {_ended(deaths)} ({reason}); "
                        f"continuing {role} of round {rnd}")
                elif action == "wait":
                    log(f"would wait to resume {run_dir.name}: loop died ({reason})")
                continue
            launch = False
            notice = False
            line = warn = ""
            with run_record.record(run_dir) as state:
                # Decided under the lock alone: cleanup may take the worktree after the read
                # above, and its WARN is owed now, as this tick's reap ends the run out of
                # every later pass's sight.
                plan = dead_loop(state, run_dir, now)
                if not plan:
                    continue
                action, deaths, reason = plan
                role, rnd = _dead_where(state, run_dir)
                left = _left(state)
                if left:
                    if left == "gone" and not state.get("dead_worktree_warned"):
                        state["dead_worktree_warned"] = now
                        warn = (f"WARN {run_dir.name}: worktree {state['worktree']} is gone; "
                                "leaving it for an explicit resume")
                elif action == "wait":
                    # The hold is on the record, not only in this pass's head: reap reads
                    # `resume_after` and leaves the dead pid alone until it passes, so the
                    # ten quiet minutes are quiet whoever looks during them.
                    _hold_live(state, deaths)
                    state["resume_after"] = _backoff_until(deaths)
                    line = (f"waiting to resume {run_dir.name}: loop died ({reason}); "
                            "next try after 10 min")
                elif action == "park":
                    transitions.interrupt(state, reason)
                    state["deaths"] = deaths
                    state.pop("resume_after", None)
                    notice = True
                    line = (f"parked {run_dir.name}: loop died ({reason}); "
                            "third death within an hour")
                elif action in ("resume", "resume-open"):
                    deaths[-1]["resumed_at"] = now
                    _arm_resume(state, deaths, now, role)
                    launch = True
                    line = (f"resumed {run_dir.name}: {_ended(deaths)} ({reason}); "
                            f"continuing {role} of round {rnd}")
            if warn:
                log(warn)
            if line:
                _note_run(run_dir, line)
                log(line)
            if notice:
                handback.notify_recovery(run_dir, run_record.read_state(run_dir) or state)
            if launch:
                launch_resume(run_dir.name, log)
        except run_record.StopRequested:
            continue
        except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            try:
                log(f"WARN cannot resume {run_dir.name}: {exc}")
            except (OSError, ValueError):
                pass


def resume_dead_jobs(dry_run=False, log=print, now=None):
    """Relaunch a job whose launcher is gone, where `job.job_admission` lets the tick.

    A job's launcher schedules its tasks, so without it the waiting ones never start: the
    dead-loop pass only carries the running one on, as a lone run.  The relaunch is the one
    `ak run resume <job>` makes -- finished tasks keep their result, a running one is
    adopted where it stands -- in the job's own scope and for its own seat.  After the
    dead-loop pass, so the run it adopts is already on its way.
    """
    from . import job as jobs
    now = time.time() if now is None else now
    for job_dir in jobs.job_dirs():
        try:
            job = jobs.read_job(job_dir)
            if (not job or not isinstance(job.get("tasks"), list)
                    or jobs.reap_job(job_dir, job)):
                continue
            admission = jobs.job_admission(job_dir, job, now=now)
            if not admission:
                continue
            if dry_run:
                log(f"would relaunch job {job_dir.name}: launcher gone; {admission}")
                continue
            with redirect_stdout(io.StringIO()):
                jobs.spawn_job_bg(job_dir, relaunch=job)
            line = f"relaunched job {job_dir.name}: launcher gone; {admission}"
            _note_run(job_dir, line)
            log(line)
        except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log(f"WARN cannot relaunch job {job_dir.name}: {exc}")


# Kept, the owner, 9 Nov 2026: this ladder frees a hung turn (58 stalls from 19 to 30 Oct), so no
# heartbeat or 60 s reconciler replaces it and the tick stays every 3 minutes (write-up rows 43, 44).
def recover_runs(cfg=None, dry_run=False, log=print, now=None):
    """One bounded pass over silent runs: detect from outside the loop, climb the ladder.

    Every `running` run silent past its recorded silence limit is handled by rung -- the step's
    tree, then the loop with a resume, then parking -- and every parked run whose notice
    was refused gets its one notice retried. Nothing else is touched.
    """
    from . import run as run_mod
    now = time.time() if now is None else now
    cfg = config.load() if cfg is None else cfg
    for run_dir, state in run_record.matching(run_record.not_ended):
        try:
            if state.get("state") == "queued" and state.get("slot_waiting"):
                # A waiter the dead-loop pass holds for its backoff -- on the record, or about
                # to be this tick, which a dry run never writes -- waits the quiet minutes out.
                if (run_record.process_active(state) or _resume_ordered(state, now)
                        or handback.launch_grace(state, now)
                        or _dead_plan(state, run_dir, now)[0] in ("wait", "wait-quiet")):
                    continue
                if dry_run:
                    log(f"would restart the slot waiter for {run_dir.name}")
                else:
                    # spawn_bg checks the receipt again under the recovery lock. Two ticks,
                    # or a manual resume beside one, can never both adopt this waiter.
                    with redirect_stdout(io.StringIO()):
                        run_mod.spawn_bg(run_dir, ["resume", run_dir.name], expected=state)
                    log(f"restarted the slot waiter for {run_dir.name}")
                continue
            if state.get("state") == "stalled" and not state.get("stalled_notified"):
                if dry_run:
                    log(f"would notify the parking of {run_dir.name} again")
                    continue
                with run_record.record(run_dir) as state:
                    if state.get("state") != "stalled" or state.get("stalled_notified"):
                        continue
                    last = (state.get("stalls") or [{}])[-1]
                    try:
                        seat = transitions.launched_session(state)
                    except config.Error:
                        seat = None
                    if tell_parked(run_dir.name, last.get("step") or "the run",
                                   seat, log):
                        state["stalled_notified"] = True
                continue
            if state.get("state") != "running":
                continue
            # A dead loop whose resume is already ordered is the dead-loop pass's, or
            # the stall ladder's own order from earlier in this tick. Measuring its
            # silence would launch a second resume on top of the one still adopting.
            if _resume_ordered(state, now) and not run_record.process_active(state):
                continue
            # Read before the silence is measured, and every tick: a freeze that begins and
            # ends between two ticks is still the host's, and a clock that only stopped once a
            # run looked stalled would have counted it.  Only the run's own process is asked --
            # a pid the kernel has handed to somebody else says nothing about this run.
            frozen = (host.frozen_cgroup(state.get("pid")) if run_record.process_active(state)
                      else None)
            if frozen or state.get("frozen_since"):
                # The stall rules never act on a run the host is holding, and the silence a
                # freeze made is not counted against it: the clock starts again at the thaw,
                # which leaves this pass -- and the one after the thaw -- with nothing to do.
                if dry_run:
                    log(f"would pause the stall clock of {run_dir.name}: {frozen}" if frozen
                        else f"would restart the stall clock of {run_dir.name} at the thaw")
                    continue
                note_freeze(run_dir, frozen, now)
                continue
            minutes = turns.stall_minutes_for(run_dir, state)
            silent = now - stall_clock(run_dir, state)
            if silent < minutes * 60:
                continue
            resume_after_lock = False
            with run_record.record(run_dir) as state:
                if state.get("state") != "running":
                    continue
                pid = state.get("pid")
                alive = run_record.process_active(state)
                if not alive:
                    kind, step, target, argv = "none", "loop gone", None, []
                else:
                    kind, step, target, argv = step_for_run(run_dir, state, pid, cfg)
                    if kind == "none":
                        step = "no child"
                allowance = stall_allowance(state, kind, minutes)
                if now - stall_clock(run_dir, state) < allowance * 60:
                    continue
                rnd = len(state.get("round_summaries") or []) + 1
                stalls = list(state.get("stalls") or [])
                line = stall_line(turns.stall_minutes_for(run_dir, state), rnd, step)
                if dry_run:
                    rung = "park" if len(stalls) >= 2 else (
                        "resume" if len(stalls) >= 1 or kind == "none" else "kill the step")
                    log(f"would {rung} {run_dir.name}, silent for {orch.span(silent)}: {line}")
                    continue
                if len(stalls) >= 2:
                    if alive:
                        if not stop_run_scope(state, log):
                            kill_tree(pid, log)
                    entry = {"time": now, "round": rnd, "step": step, "action": "parked"}
                    handback.park_stalled(run_dir, state, entry)
                    with (run_dir / "log.txt").open("a") as fh:
                        fh.write(f"[{time.strftime('%H:%M:%S')}] {line}; parked as stalled\n")
                    entry["time"] = run_last_write(run_dir) or entry["time"]
                    state["stalls"] = [*(state.get("stalls") or [])[:-1], entry]
                    try:
                        seat = transitions.launched_session(state)
                    except config.Error:
                        seat = None
                    if tell_parked(run_dir.name, step, seat, log):
                        state["stalled_notified"] = True
                    log(f"{run_dir.name}: {line}; parked as stalled")
                elif len(stalls) >= 1 or kind == "none":
                    if alive:
                        if not stop_run_scope(state, log):
                            kill_tree(pid, log)
                    action = "resumed"
                    if kind == "worker":
                        # A stuck reviewer is the loop's own fallback to replace, not the
                        # executor: only a worker turn hands over.
                        before = state.get("executor")
                        try:
                            new = staffing.handover_executor(
                                state, cfg, "stalled", log=lambda line: _note_run(run_dir, line))
                        except (config.Error, OSError, ValueError, KeyError, TypeError,
                                AttributeError):
                            new = None
                        if new:
                            # the resume below reads this handover as it reads its own
                            staffing.handed_from(run_dir, state, before)
                        action = f"resumed with handover to {new}" if new else "resumed"
                    entry = {"time": now, "round": rnd, "step": step, "action": action}
                    # reap leaves this killed loop alone; the resume below adopts it
                    state["stall_resume_at"] = now
                    note_stall(run_dir, state, entry, f"{line}; {action}")
                    resume_after_lock = True
                    log(f"{run_dir.name}: {line}; {action}")
                else:
                    current = dict(loop_children(pid)) if alive else {}
                    if (target is not None and current.get(target) == argv
                            and target != os.getpid()):
                        kill_tree(target, log)
                        action = "killed step"
                    else:
                        action = "step already gone"
                    note_stall(run_dir, state, {"time": now, "round": rnd, "step": step,
                                                "action": action}, line)
                    log(f"{run_dir.name}: {line}")
            if resume_after_lock:
                launch_resume(run_dir.name, log)
        except run_record.StopRequested:
            continue  # a stop landed mid-pass; the deliberate end stands, nothing to check
        except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            try:
                log(f"WARN cannot check run {run_dir.name}: {exc}")
            except (OSError, ValueError):
                pass


def resume_waiting_login(dry_run=False, log=print, now=None):
    """Resume `waiting_login` runs whose harness can authenticate again, silently.

    The road an `exhausted` run takes when its window refills, for the other thing a run
    parks on: `ak run resume <id> --bg`, detached, never waited on, at most once per
    RESUME_EVERY per run, and never a word to anybody -- the run parked itself and picks
    itself up.  Nothing is handed over and nothing is re-picked: the work was never at
    fault, so it goes on in the same worktree, the same round and the same conversation.
    A run whose worktree is gone is left for an explicit resume, with one WARN.
    """
    from . import run as run_mod
    now = time.time() if now is None else now
    answers = {}
    for run_dir, state in run_record.matching(run_record.not_ended):
        try:
            if state.get("state") != "waiting_login":
                continue
            harness = state.get("waiting_for")
            if harness not in answers:
                # a `yes` and nothing else: an adapter that could not answer is not a login
                # coming back, and restarting work on one would spend a turn on a wall
                answers[harness] = worker.auth_ok(harness)[0] is True if harness else False
            if not answers[harness]:
                # Still logged out, and the row says which login it waits for.  Whatever an
                # earlier pass left on the record about a login being back, and about pacing
                # the launch it tried, belongs to an episode that is over: the mark comes off
                # or this run goes on reading `waiting to resume` while its seat reads
                # `working` and nobody is told the login went out again, and the pacing stamp
                # comes off with it or the next recovery would sit out a window that was
                # timed against the last one.  Written only where there is something to take
                # off, so an ordinary outage costs the same nothing it always did.
                if state.get("login_back_at") or state.get("login_resume_at"):
                    with run_record.record(run_dir) as state:
                        if state.get("state") == "waiting_login":
                            state.pop("login_resume_at", None)
                            if state.pop("login_back_at", None) is not None:
                                log(f"{run_dir.name}: the {harness} login went out again")
                continue
            with run_record.record(run_dir) as state:
                if state.get("state") != "waiting_login":
                    continue
                # The login is back, and that goes on the record before anything below can
                # skip this pass.  Only the launch is paced; what the run and its seat say is
                # not, and a run waiting out a window must never go on reporting a login that
                # is no longer expired.
                if not state.get("login_back_at") and not dry_run:
                    state["login_back_at"] = now
                last = state.get("login_resume_at")
                if (isinstance(last, (int, float)) and not isinstance(last, bool)
                        and 0 <= now - last < RESUME_EVERY):
                    continue    # a recent launch is still on its way, or a failure is throttled
                wt = state.get("worktree")
                if not wt or not Path(wt).is_dir():
                    if dry_run:
                        log(f"would interrupt {run_dir.name}: the {harness} login is back "
                            f"but its worktree {wt or '(none)'} is gone")
                        continue
                    # The login is back and the work is not.  This run waits for no login any
                    # more, and leaving it saying so would send the owner to `/login` for a
                    # worktree nothing there can restore: it is an interruption, which is the
                    # state that names its own reason and offers its own number.
                    reason = (f"The {harness} login is back, but this run's worktree "
                              f"{wt or '(none)'} is gone; it cannot be resumed where it "
                              "stopped.")
                    for key in ("waiting_for", "login_resume_at", "login_back_at"):
                        state.pop(key, None)   # it waits on no login, so it marks none
                    transitions.interrupt(state, reason)
                    log(f"WARN {run_dir.name}: {reason}")
                    continue
                if dry_run:
                    log(f"would resume {run_dir.name}: {harness} can authenticate again")
                    continue
                # the stamp lands before the child owns the run: spawn_bg only adopts a
                # record that still reads exactly like this one, and puts it back when the
                # launch never starts: retried on a later tick, never written after the fact.
                # `login_back_at` said the wait was over before the pacing above could skip
                # this pass, so nothing goes on telling the owner to log in to something he
                # already has, whatever happens to the launch now.
                state["login_resume_at"] = now
            decided = dict(state)
            try:
                with redirect_stdout(io.StringIO()):
                    run_mod.spawn_bg(run_dir, ["resume", run_dir.name], expected=decided,
                                     park_as=True)
            except (config.Error, OSError) as exc:
                log(f"WARN could not resume {run_dir.name}: {exc}")
                continue
            log(f"resumed {run_dir.name}: the {harness} login is back")
        except run_record.StopRequested:
            continue  # a stop landed mid-pass; the deliberate end stands, nothing to check
        except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            try:
                log(f"WARN cannot check run {run_dir.name}: {exc}")
            except (OSError, ValueError):
                pass


def _continue_with(cfg, providers, state, own, *roles):
    """(lists, why) run `state` may resume on, in turn: every pick of each of `roles` on its main
    marks or on its fallback, all on their main first.  What the seat it was launched from is
    marked with now, where the config still offers any and they are not its main, comes ahead of
    both and is its main from then on, so `continued` keeps nothing of that role.  A role it
    continued (`continued`) has the
    marks it left as its main and its own (`own`) as its fallback; any other its own, and the
    continue-with marks of the seat it was launched from, or of [defaults] for a run of none, as
    they stand now, less its own and any the config no longer offers.  The lists hold both roles,
    one not rebound as its own, so reviewers that followed the builders stay those they were;
    its own on every role are ({}, None).  A role none of whose own a launch would staff it from
    (`staffing.pair_refusal`'s rule: unready, barred, gone, or none marked, as reviewers of a run
    reviewing nothing) waits on no usage, so has nothing to continue from; a seat with no record,
    or one that will not read, nothing to continue with."""
    continued, table, marked = state.get("continued") or {}, {}, {}
    try:
        seat = transitions.launched_name(state)
        if seat:
            seat, held = config.followed_session(seat)
            if held is not None:
                # validate as load_session does without _fall_back inventing offered[0] for an
                # emptied role
                config._validate_session(cfg, seat, held, prune=True)
                table = held.get("continue_with") or {}
                marked = {"workers": held.get("workers"), "reviewers": role_choices.reviewers(held)}
        else:
            table = (cfg["defaults"] or {}).get("continue_with") or {}
    except config.Error:
        pass
    offered = config.offered(cfg)
    choices = []    # each role's (marks, what `continued` then keeps of it, why), main first
    for role in roles:
        stays = (own[role], continued.get(role), None)
        # The owner, 22 Dec 2026, of a seat whose one reviewer was out for days: "make it have
        # the same models as the other sessions, so it can also continue": its run already
        # waiting stayed on the reviewer taken off it
        now = [name for name in marked.get(role) or () if name in offered]
        main = {name for name in continued.get(role, own[role]) if name in offered}
        choices.append([(now, None, f"{role} are now {', '.join(now)}, as its session is marked")]
                       if now and {*now} != main else [])
        if role in continued:
            left = continued[role]
            choices[-1] += [(left, None, f"{role} go back to {', '.join(left)}: one of them can "
                                         "run again"), stays]
            continue
        marks = [name for name in table.get(role, ()) if name in offered and name not in own[role]]
        waits = any(name in offered and not usage.unready(cfg, name, providers)
                    and not (role == "reviewers" and staffing.barred_reviewer(cfg, name))
                    for name in own[role])
        choices[-1].append(stays)
        if waits and marks:
            choices[-1].append((marks, own[role], f"{role} continue with {', '.join(marks)}: "
                                                  f"none of {', '.join(own[role])} can run now"))
    for picked in itertools.product(*choices):
        why = "; ".join(said for _, _, said in picked if said)
        if not why:
            yield {}, None
            continue
        kept = {**continued, **{role: left for role, (_, left, _) in zip(roles, picked)}}
        yield {**own, **{role: marks for role, (marks, _, _) in zip(roles, picked)},
               "continued": {role: left for role, left in kept.items() if left}}, why


def parked_pick(cfg, providers, workers, state, now):
    """(why, moved, executor, reviewer, skipped) an `exhausted` run resumes on, or None while
    nothing can run.  The tick reads `cfg`, `providers` (`usage.readiness`), `workers` (the list
    for a record that holds none) and `now` once a pass and hands them in; the picks beneath read
    seats, logins and the clock themselves.  The resume's own pick
    (`staffing.resume_models`) finds a worker that can execute again, or, needing none, an
    eligible reviewer can review again -- where none of its own can, on its roles' continue-with
    marks where those can, and before anything else on the marks its continued roles left where
    those can (`_continue_with`).  A pick no list could ever staff raises its refusal."""
    saved = state.get("executor")
    bound, review_bound = config.role_groups(
        cfg, staffing.run_workers(cfg, state), state.get("reviewers"))
    bound = bound if bound is not None else workers
    own = {"workers": bound, "reviewers": review_bound if review_bound is not None else bound}
    backoff = staffing.refusal_backoff(state, now)
    if not staffing.resume_needs_executor(state):
        roles = ("reviewers",) if state.get("review_pr") else ("workers", "reviewers")
        continued = state.get("continued") or {}
        for moved, why in _continue_with(cfg, providers, state, own, *roles):
            lists = {**own, **moved}
            if ((lists["workers"], moved.get("continued", continued).get("workers"))
                    != (own["workers"], continued.get("workers"))
                    and not any(m not in backoff for m, _ in staffing.executable_models(
                        cfg, providers, lists["workers"], now, reviewers=lists["reviewers"]))):
                continue
            reviewers = staffing.reviewable_models(
                cfg, providers, lists["reviewers"], now, executor=saved,
                writers=staffing.review_writers(state))
            if reviewers:
                return why or f"reviewer {reviewers[0][0]} eligible again", moved, saved, None, []
        return None
    refused, skipped = None, []
    roles = ("workers",) if run_record.review_off(state) else ("workers", "reviewers")
    for moved, why in _continue_with(cfg, providers, state, own, *roles):
        skipped.clear()     # the log names what the pick resuming it left out
        try:
            chosen, reviewer = staffing.resume_models(
                cfg, providers, {**state, **moved}, skipped.append,
                workers=workers, skip=backoff)
        except turns.QuotaDry:
            continue
        except config.Error as exc:
            refused = refused or exc  # said only where no pair can run
            continue
        why = why or f"{config.model(cfg, chosen)['provider']} window refilled"
        return why, moved, chosen, reviewer, skipped
    if refused:
        raise refused
    return None


def bind_parked(cfg, run_dir, state, picked, now):
    """Write `parked_pick`'s answer on `state`, and in the run's log each worker it left out:
    only once it resumes the run, so a run waiting through pass after pass gets no line."""
    why, moved, chosen, reviewer, skipped = picked
    for line in skipped:
        _note_run(run_dir, line)
    if moved:
        # The owner, 1 Dec 2026, of the model marks of every role: "I want the
        # following main models, but if out of usage, then continue with the
        # following model/s"; 3 Dec 2026: "when the main model comes back, then the
        # system should switch automatically back from the fallback model".
        # Rebound here alone, so every later pick reads the run's one list as ever:
        # it stays on them while it runs, and a later wait goes back to the marks
        # `continued` keeps before anything else, once one of them can run.
        _note_run(run_dir, why)
        state.update(moved)
    saved = state.get("executor")
    if chosen != saved:
        state.setdefault("executor_history", []).append(
            {"at": now, "from": saved, "to": chosen, "reason": "dry"})
        config.sync_role(cfg, state, "executor", chosen)
        state["executor"], state["exec_session"] = chosen, None
    if reviewer:
        staffing.replace_reviewer(state, reviewer, cfg=cfg)


def resume_exhausted(cfg=None, providers=None, workers=None, dry_run=False, log=print,
                     now=None):
    """Resume `exhausted` runs whose window refilled or whose reviewer is back, silently.

    Every run in state `exhausted` is checked against the usage providers the tick
    already read: a run whose worktree is gone is left for an explicit resume, with a
    WARN, however dry every provider is; a run whose worktree still exists is resumed
    on what `parked_pick` finds can run.  The resume is the one the command runs
    (`ak run resume <id> --bg`, detached, never waited on), handing over
    to that worker when the saved executor is still dry.  One log line per resume:
    `resumed <id>: <provider> window refilled`.  Retry metadata goes on disk before
    the child owns the run, so a start that fails is retried on a later tick -- at
    most once per RESUME_EVERY per run, as a WARN -- and a run whose resume never
    started stays `exhausted`: still waiting, still silent, never a notification.
    A transport resume that fails again waits out the hour like an error before the
    next one, so a dead reviewer costs reviewer turns by the hour, not by the tick.
    A run a later merged run replaced is stood down, marked `replaced`, never
    resumed: its work is done, elsewhere, and no wait survives on it.  Any other run of a job
    is its job's to resume, never the tick's.
    """
    from . import menu as menu_mod, run as run_mod
    now = time.time() if now is None else now
    cfg = config.load() if cfg is None else cfg
    providers = usage.collect(cfg) if providers is None else providers
    asked = False
    workers = config.workers(cfg) if workers is None else workers
    found = run_record.runs_now()
    index = transitions.supersession_index(
        state for run_dir, state in found if state and not menu_mod.smoke_run(state))
    for run_dir, state in found:
        try:
            if not state or state.get("state") != "exhausted":
                continue
            # a quota run waits on a window; a run off a dead reviewer waits on a reviewer
            # being eligible again.  Anything else exhausted waits on nobody by itself, and
            # `transitions.going` reads the same test, so it keeps no seat working either.
            waits = transitions.exhausted_wait(state)
            if not waits:
                continue  # only a run waiting on a window or a reviewer is tick-resumable
            transport = waits == "reviewer"
            if not asked:
                # every pick below gives a role, so each harness is asked whether it can run:
                # once a pass, and only when a run waits on a pick, never on an empty tick
                providers, asked = usage.readiness(cfg, providers), True
            with run_record.record(run_dir) as state:
                if state.get("state") != "exhausted":
                    continue
                waits = transitions.exhausted_wait(state)
                if not waits:
                    continue
                if transitions.is_superseded(state, None, index, merged_only=True):
                    # a later merged run did the work: the tick stands down, marked
                    # `replaced`, so `going` stops reading a wait nothing will lift
                    if not dry_run and not state.get("replaced"):
                        state["replaced"] = True
                    continue
                if state.get("job_id"):
                    continue  # its job resumes it (`job.job_adopt_worker`): two would race
                transport = waits == "reviewer"
                last = state.get("exhausted_resume_at")
                if (isinstance(last, (int, float)) and not isinstance(last, bool)
                        and 0 <= now - last < RESUME_EVERY):
                    continue  # a recent launch is still on its way, or a failure still throttled
                wt = state.get("worktree")
                if not wt or not Path(wt).is_dir():
                    if dry_run:
                        log(f"would leave {run_dir.name} alone: worktree {wt or '(none)'} "
                            f"is gone")
                        continue
                    if last is None:
                        # one WARN for the life of the missing worktree, not one per
                        # pass: the stamp below stays put so later ticks stay silent.
                        state["exhausted_resume_at"] = now
                        log(f"WARN {run_dir.name} is exhausted but its worktree "
                            f"{wt or '(none)'} is gone; leaving it for an explicit resume")
                    continue
                if (transport and not staffing.resume_needs_executor(state)
                        and isinstance(last, (int, float)) and not isinstance(last, bool)
                        and 0 <= now - last < transitions.ERROR_RETRY_CAP):
                    continue  # re-resumed within the hour: a dead reviewer gets an
                    # hour like an error, not a reviewer turn every ten minutes
                picked = parked_pick(cfg, providers, workers, state, now)
                if not picked:
                    continue
                why = picked[0]
                if dry_run:
                    log(f"would resume {run_dir.name}: {why}")
                    continue
                bind_parked(cfg, run_dir, state, picked, now)
                state["exhausted_resume_at"] = now
            decided = dict(state)
            try:
                with redirect_stdout(io.StringIO()):
                    run_mod.spawn_bg(run_dir, ["resume", run_dir.name], expected=decided,
                                     park_as=True)
            except (config.Error, OSError) as exc:
                log(f"WARN could not resume {run_dir.name}: {exc}")
                continue
            log(f"resumed {run_dir.name}: {why}")
        except run_record.StopRequested:
            continue  # a stop landed mid-pass; the deliberate end stands, nothing to check
        except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            try:
                log(f"WARN cannot check run {run_dir.name}: {exc}")
            except (OSError, ValueError):
                pass


def resume_errored(dry_run=False, log=print, now=None):
    """Retry errors the seat still waits on, with the loop's transient ladder.

    Every resumable run in state `error` carries its next retry on its record --
    stamped when the run ended, on the rungs of a worker turn's own retries,
    then hourly.  A run the stamp says is due is resumed the way the
    command resumes it (`ak run resume <id> --bg`, detached, never waited on),
    and the rung climbs before the child owns the run, so a start that fails is
    retried on a later tick at the next rung up -- and a run whose resume never
    started stays `error`: still waiting, still silent, never a notification.

    Only a resumable error is scheduled at all: a worktree still there, the keys
    a resume replays, a task that still parses, and no job of its own to settle it.
    Anything else was never stamped, or loses its stamp here with one WARN, and
    reads parked for a person.
    A handed-back, carded or acknowledged ending, one at least a day old, or one
    with no launch session still on record loses its stamp and waits for a person.
    An error a later merged run replaced is retried never: its retry stamps go the
    way an inadmissible ending's do, and with them the wait they kept.
    """
    from . import menu as menu_mod, run as run_mod
    now = time.time() if now is None else now
    found = run_record.runs_now()
    index = transitions.supersession_index(
        state for run_dir, state in found if state and not menu_mod.smoke_run(state))
    for run_dir, state in found:
        try:
            if not state or state.get("state") != "error":
                continue
            with run_record.record(run_dir) as state:
                if state.get("state") != "error":
                    continue
                if transitions.is_superseded(state, None, index, merged_only=True):
                    # a later merged run did the work: the stamps go, as an
                    # inadmissible ending's do, so `going` ends with them
                    if not dry_run and ("error_retry_at" in state
                                        or "error_retries" in state):
                        transitions.drop_error_retry(state)
                    continue
                reason = ("cannot be resumed where it stopped"
                          if not transitions.error_resumable(state, run_dir) else
                          "ending is no longer admitted for automatic retry"
                          if not transitions.tick_admission(state, now=now) else None)
                if reason:
                    if "error_retry_at" in state or "error_retries" in state:
                        if dry_run:
                            log(f"would leave {run_dir.name} parked for a person: {reason}")
                        else:
                            transitions.drop_error_retry(state)
                            log(f"WARN {run_dir.name}: {reason}; leaving it parked for a person")
                    continue
                at = state.get("error_retry_at")
                if dry_run:
                    if not (isinstance(at, (int, float)) and not isinstance(at, bool)):
                        log(f"would schedule {run_dir.name}: error retry")
                    elif now >= at:
                        log(f"would resume {run_dir.name}: error retry due")
                    continue
                if not (isinstance(at, (int, float)) and not isinstance(at, bool)):
                    # an old record, from before errors were scheduled: no rung
                    # survives without its hour, so the ladder starts at the bottom.
                    transitions.schedule_error_retry(state, now=now)
                    at = state["error_retry_at"]
                if now < at:
                    continue  # the ladder has not run out yet; a later tick fires it
                retries = state.get("error_retries")
                retries = retries if isinstance(retries, int) and not isinstance(
                    retries, bool) and retries >= 0 else 0
                state["error_retries"] = retries + 1
                transitions.schedule_error_retry(state, now=now)
            decided = dict(state)
            try:
                with redirect_stdout(io.StringIO()):
                    run_mod.spawn_bg(run_dir, ["resume", run_dir.name], expected=decided,
                                     park_as=True)
            except (config.Error, OSError) as exc:
                log(f"WARN could not resume {run_dir.name}: {exc}")
                continue
            log(f"resumed {run_dir.name}: error retry {decided.get('error_retries')}")
        except run_record.StopRequested:
            continue  # a stop landed mid-pass; the deliberate end stands, nothing to check
        except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            try:
                log(f"WARN cannot check run {run_dir.name}: {exc}")
            except (OSError, ValueError):
                pass


def resume_waiting(dry_run=False, log=print, now=None, run=None):
    """Park rebase-conflict FAILs as `waiting`, and resume them after main moves.

    A FAIL whose merge note is a rebase conflict, with rounds still to spend, is
    no verdict on the work: the branch tripped over main, and main keeps moving.
    The tick parks it `waiting` on its upstream at the sha a fetch reads now, and
    resumes it -- the command's own resume, detached, never waited on -- on the
    first pass that reads another sha there, or, for a run parked on a red target,
    that finds the run repairing it no longer holding that sha (`repair_open`).  A
    fetch that fails, or a ref that will not parse, is not a move: the waiter keeps
    waiting, silently.  A
    worktree that is gone cannot be resumed at all, so that run becomes an
    interruption naming what is really wrong, the way a login run's does.  A
    conflict FAIL at its budget stays a FAIL: more rounds are the owner's
    decision, never the tick's.  A run already parked by the merge step resumes
    regardless of its task budget: conflict rounds spend no task round.
    Every wait must still pass admission before a fetch or resume: waits left by
    an older tick do not keep permission after a telling, a lost seat or a day.
    A landing-line member belongs to the lander, so this pass leaves it alone.
    A dry run names what it would park and resume, and fetches nothing: a fetch
    moves the very refs it reports on.  A job's run is its job's: the tick's pass
    leaves it, and the job's own ladder passes it as `run` to resume its wait.
    """
    from . import behind, land, run as run_mod
    now = time.time() if now is None else now
    lines = set() if run else behind.lines()     # those owing a suite, whoever waits there
    for run_dir in [run] if run else run_record.run_dirs():
        try:
            state = run_record.read_state(run_dir, reuse=not run)
            if not state or state.get("state") not in ("fail", "waiting"):
                continue
            if name := transitions.landing_line(state):
                lines.add(name)
                continue    # saved verdicts also retry a wake that never started
            if state.get("job_id") and not run:
                continue
            if state.get("state") == "fail" and not transitions.parkable_conflict(
                    state, run_dir, now=now):
                continue
            if state.get("state") == "waiting":
                if not transitions.tick_admission(state, now=now):
                    continue
                wt = state.get("worktree")
                if not wt or not Path(wt).is_dir():
                    if dry_run:
                        log(f"would interrupt {run_dir.name}: waiting on a merge, but its "
                            f"worktree {wt or '(none)'} is gone")
                        continue
                    with run_record.record(run_dir) as state:
                        if (state.get("state") != "waiting"
                                or transitions.landing_line(state)
                                or not transitions.tick_admission(state, now=now)):
                            continue
                        wt = state.get("worktree")
                        if wt and Path(wt).is_dir():
                            continue  # back while the pass looked; the wait stands
                        reason = ("this run's worktree "
                                  f"{wt or '(none)'} is gone; it cannot be resumed where it "
                                  "stopped.")
                        transitions.interrupt(state, reason)
                    log(f"WARN {run_dir.name}: {reason}")
                    continue
                last = state.get("waiting_resume_at")
                if (not dry_run and isinstance(last, (int, float))
                        and not isinstance(last, bool) and 0 <= now - last < RESUME_EVERY):
                    continue  # a recent launch is still on its way, or a failure is throttled
                ref = (state.get("waiting_on") or {}).get("ref") or transitions.conflict_upstream(
                    state)
                if dry_run:
                    log(f"would resume {run_dir.name} after the next merge to {ref}")
                    continue
                sha = transitions.upstream_sha(wt, ref)
                if sha is None:
                    continue  # origin did not answer; the waiter keeps waiting, silently
                with run_record.record(run_dir) as state:
                    if (state.get("state") != "waiting"
                            or transitions.landing_line(state)
                            or not transitions.tick_admission(state, now=now)):
                        continue
                    waiting_on = state.get("waiting_on") or {}
                    if not waiting_on.get("sha"):
                        # no baseline to move from: this pass takes one, and the next
                        # merge after it, or the repair it names letting go, resumes the run.
                        waiting_on = {**waiting_on, "ref": ref, "sha": sha}
                        state["waiting_on"] = waiting_on
                        log(f"{run_dir.name} waits on {ref} at {sha[:12]}")
                        continue
                    repair = waiting_on.get("repair")
                    if sha != waiting_on.get("sha"):
                        why = f"{ref} moved ({(waiting_on.get('sha') or '')[:12]}..{sha[:12]})"
                    elif repair and not handback.repair_open(
                            run_record.read_state(config.RUNS / repair) or {}, sha):
                        why = f"its repair {repair} ended"
                    else:
                        continue  # main has not moved; the waiter keeps waiting, silently
                    state["waiting_resume_at"] = now
                decided = dict(state)
            else:
                ref = transitions.conflict_upstream(state)
                if dry_run:
                    log(f"would park {run_dir.name} waiting on {ref}")
                    continue
                wt = state.get("worktree")
                sha = transitions.upstream_sha(wt, ref)
                if sha is None:
                    continue  # origin did not answer; the FAIL keeps for the next pass
                with run_record.record(run_dir) as state:
                    if state.get("state") != "fail" or not transitions.parkable_conflict(
                            state, run_dir, now=now):
                        continue
                    state.update(state="waiting", error=state.get("merge_note"),
                                 waiting_on={"ref": ref, "sha": sha})
                    state.pop("recovery_pending", None)  # the wait is the tick's now
                    # a telling still pending is superseded with it: nothing delivers a
                    # hand-back for a waiting run, so the mark would only ever overcount
                    # the seat's hand-backs waiting
                    state.pop("handback_pending", None)
                    state.pop("handback_wait_reason", None)
                    state.pop("waiting_resume_at", None)  # a new wait paces its own launch
                log(f"parked {run_dir.name} waiting on {ref} at {sha[:12]}")
                continue
            try:
                # a job's threads share its stdout: swapping it would swallow their lines
                with nullcontext() if run else redirect_stdout(io.StringIO()):
                    run_mod.spawn_bg(run_dir, ["resume", run_dir.name], expected=decided,
                                     park_as=True)
            except (config.Error, OSError) as exc:
                log(f"WARN could not resume {run_dir.name}: {exc}")
                continue
            log(f"resumed {run_dir.name}: {why}")
        except run_record.StopRequested:
            continue  # a stop landed mid-pass; the deliberate end stands, nothing to check
        except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            try:
                log(f"WARN cannot check run {run_dir.name}: {exc}")
            except (OSError, ValueError):
                pass
    for name in sorted(lines):
        if dry_run:
            log(f"would start lander for {name}")
        else:
            land.start_line(config.RUNS / name, log)


def revive_seats(cfg, log):
    """Bring back a seat whose harness died owing work: a run it launched still going, or a
    turn, a question to the owner or background work its process cut off.

    A seat the listing shows exited, restarting or resumable -- its process gone, however it
    went -- is reopened on its saved conversation when it was cut off owing (`cut_off`), on a
    conversation its own, and typed the line read with it, before the reopen; else, with a run
    of its own still running or queued, told the run is still going.  One that died idle
    holding nothing or only a watch stays gone.  `reopened_at` in the seat's state file lists
    each death since the seat was last seen live, written before the launch so one that fails
    is not repeated every tick: one still dead DEAD_BACKOFF after the last is a new death, and
    the third inside DEAD_WINDOW is not reopened but asked of the owner, once, as runs are bounded.
    One left to its owner stays closed, and they are told so (`left_closed`).
    A seat the owner stopped stays stopped.  The owner hears only when the reopen fails or the
    seat keeps dying.  tmux is asked only with something to do: a run going, a seat not
    closed that died owing, or a marker to clear.  Every tick files a seat with
    no project from the run records read here (`orch.file_projectless`), a run going or not.
    A failed reopening stands beside the marker (`unopened`), never as a question of the
    conversation's: over as the seat is seen live or closed, or as the run it was about ends,
    which hands itself back.  Background work that ends tells nobody, so that failure stands.
    """
    going, states = {}, []
    for run_dir in run_record.run_dirs():
        state = run_record.read_state(run_dir, shared=True)
        if state:
            states.append(state)
        if not state or state.get("state") not in run_record.ACTIVE:
            continue
        try:
            seat = transitions.launched_session(state)
        except config.Error:
            continue
        if seat:
            going.setdefault(seat, (run_dir, state))
    kept = config.session_records()
    orch.file_projectless([{**record, "name": name} for name, record in kept.items()], states)
    cut = {name: death for name, record in kept.items()
           if not seat_ended_by_owner(name)
           and orch.resumable(record) and (death := cut_off(cfg, name))[0]}
    if not going and not cut and not any(seat_read(name).get("reopened_at") for name in kept):
        return
    for session in orch.listing():
        name = session["name"]
        marks = seat_read(name)
        if not any(session.get(key) for key in ("exited", "restart", "resumable")):
            if marks.get("reopened_at"):
                # An attempt to clear it only once the reopened turn ended failed three review
                # rounds on 24 Oct 2026: no one signal says a turn ended on every harness (an
                # unsent draft, a permission card and a question asked mid-turn each misread
                # it).  Repeated deaths are bounded by time instead, as a run's are, below.
                # live again: the next death is a new one
                seat_write(name, reopened_at=None, unopened=None)
            continue
        closed = seat_closed(name) or marks.get("closed_by_owner")
        if closed or name not in going and name not in cut:
            if (failed := marks.get("unopened")) and (closed or failed["run"]):
                seat_write(name, unopened=None)
            continue
        if left_closed(cfg, name, log):
            continue
        died, deaths = time.time(), marks.get("reopened_at") or []
        deaths = deaths if isinstance(deaths, list) else [deaths]   # an older install kept one
        if deaths and died - deaths[-1] < DEAD_BACKOFF or len(deaths) > 2:
            continue    # the same death, or the third, already the owner's until seen live
        deaths = [at for at in deaths if died - at < DEAD_WINDOW]
        cutoff, line = cut.get(name, (None, None))
        if name in going:
            run_dir, state = going[name]
            run_id, title = run_dir.name, state.get("title") or run_dir.name
            owed, about = f"while run {run_id} ({title}) is still going", f"continue {run_id}"
            say = f"continue {title}"
        else:
            owed, about = ("in the middle of a turn or a question to you", "go on with its turn"
                           ) if cutoff == "turn" else (
                "while it held background work", "pick up its background work")
            say = "continue"
        seat_write(name, reopened_at=[*deaths, died], unopened=None)
        if len(deaths) == 2:
            why = "it died again both times it was reopened within the hour"
        elif cutoff:
            asking_again(name, line)
            why = revive(name, line, log, cfg, prepare=lambda line: line)
        else:
            why = revive(name, f"continue: your run {run_id} ({title}) is still going; "
                               "pick up where you left off", log, cfg,
                         prepare=lambda line: handback.seat_notice(
                             line, state, run_dir, f"run {run_id} is still going.",
                             "Pick up where you left off."))
        if why is None:
            log(f"reopened {name}" + (f" and asked it to {about}" if line or not cutoff else ""))
            continue
        text = (f"Its orchestrator session {name} is gone {owed}. agentkit tried to reopen the "
                f"seat and could not: {why}. Press its number in the menu, then say: {say}.")
        seat_write(name, unopened={"text": " ".join(text.split()), "at": died,
                                   "run": name in going})
        notify.transition(name, log=log, wait=0)     # paged at once: nobody is in it to wait for
        log(f"could not reopen {name}; asked the user to {about}")


def gh_json(cwd, *args, timeout=120):
    """The parsed JSON a gh command prints, or (None, why)."""
    try:
        proc = subprocess.run(["gh", *args], cwd=str(cwd if cwd.is_dir() else config.REPO), capture_output=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL,
                              env={**config.child_env(), "GIT_TERMINAL_PROMPT": "0",
                                   "GH_PROMPT_DISABLED": "1"})
    except subprocess.TimeoutExpired:
        return None, "gh timed out"
    except OSError as exc:
        return None, f"gh: {exc}"
    if proc.returncode != 0:
        return None, (proc.stdout + proc.stderr).strip()[:300]
    try:
        data = config.json_pages(proc.stdout) if "--paginate" in args else json.loads(proc.stdout)
        return data, ""
    except ValueError as exc:
        return None, f"gh printed no JSON ({exc})"


def checkouts():
    if not config.CODE.is_dir():
        return []
    return sorted(d for d in config.CODE.iterdir() if (d / ".git").exists())


def pages(cwd, endpoint, key=None, *args):
    """Flatten REST array pages or a search response's items arrays."""
    data, why = gh_json(cwd, "api", "--paginate", endpoint, *args)
    if isinstance(data, list) and key:
        data = [page.get(key) if isinstance(page, dict) else None for page in data]
    if not isinstance(data, list) or any(not isinstance(page, list) for page in data):
        return None, why or "gh did not return arrays of pages"
    return [item for page in data for item in page], ""


def reviewed_on_github(url, sha, me):
    """Did this account already post an agentkit review of that head?  For a lost state file."""
    data, _ = gh_json(config.RUNS, "pr", "view", url, "--json", "reviews")
    for review in (data or {}).get("reviews") or []:
        if (isinstance(review, dict) and (review.get("author") or {}).get("login") == me
                and MARKER in (review.get("body") or "")
                and (review.get("commit") or {}).get("oid") == sha):
            return True
    return False


def settled(entry, dry_run=False):
    """What became of the review run an entry names: `done`, `pending` or `failed`.

    Recording a launch is not recording a review.  The run may have died on the provider, on
    the checkout, or on posting; only a run that ended with its review on GitHub settles the
    head.  An entry with no run came from a review found on GitHub, which is settled by nature.
    """
    if not entry.get("run"):
        return "failed" if entry.get("error") else "done"
    run_dir = config.RUNS / entry["run"]
    st = run_record.read_state(run_dir)
    if st is None:
        return "failed"
    if dry_run:
        if st.get("state") in run_record.ACTIVE and not run_record.process_active(st):
            return "pending"  # interruption requires an explicit recovery choice
    else:
        st = handback.reap(run_dir, st)
    if st.get("state") in run_record.ACTIVE or transitions.needs_recovery(st):
        return "pending"
    if st.get("state") == "stopped":
        return "done"  # deliberately ended: never relaunched, whatever the head does
    if (st.get("state") in ("pass", "fail") and st.get("review_posted")
            and not st.get("review_stale")
            and (not entry.get("sha") or st.get("head_sha") == entry["sha"])):
        return "done"
    return "failed"


def launch(*words):
    """`ak run <words> --bg`, nobody's whoever typed `ak watch`; the run id it printed."""
    asked = f"ak run {' '.join(words)} --bg"
    proc = subprocess.run([sys.executable, str(config.REPO / "bin" / "ak"), "run", *words, "--bg"],
                          capture_output=True, encoding="utf-8", errors="replace",
                          env=config.owner_env())
    if proc.returncode != 0:
        raise config.Error(f"{asked} exited {proc.returncode}: "
                           f"{(proc.stdout + proc.stderr).strip()[-300:]}")
    lines = proc.stdout.splitlines()
    for line in reversed(lines):
        if line.endswith("/result.md"):
            return line.rsplit("/", 2)[-2]
    raise config.Error(f"{asked} printed no result path")


# GitHub's word for an author with access to the repository.
WITH_ACCESS = ("OWNER", "MEMBER", "COLLABORATOR")


def incoming(state, me, dry_run, log):
    """Other people's open PRs on this account's repos: review each head once.

    A review runs a model, and after it the suite, over the PR's code with the repository's own
    variables, so one by somebody without access to the repository, as anybody can open on a
    public one, starts none: that is `ak run --review-pr`, by hand.
    """
    from .deliver import remote_key

    repos = {}
    for repo in checkouts():
        origin = gitcall.git(repo, "remote", "get-url", "origin", check=False)
        name, key = gitcall.owner_name(origin), remote_key(origin)
        if name.split("/", 1)[0] == me.lower():
            # Local origins follow the owner/name convention of run.local_checkout.
            key = name if key == origin else re.sub(
                r"^(?:ssh|www)\.github\.com/", "github.com/", key)
            repos[key] = repo
    prs, why = pages(config.RUNS, "search/issues", "items", "-X", "GET", "-f",
                     f"q=is:pr is:open draft:false user:{me} -author:{me}", "-f", "per_page=100")
    if not isinstance(prs, list):
        log(f"WARN incoming PR discovery failed: {why}")
        return
    for found in prs:
        url = (found.get("pull_request") or {}).get("html_url")
        parts = urlsplit(url or "")
        name = "/".join(parts.path.strip("/").split("/")[:2]).lower()
        repo = repos.get(f"{parts.hostname}/{name}") or repos.get(name)
        if (not url or not found.get("number") or repo is None or found.get("draft")
                or found.get("author_association") not in WITH_ACCESS
                or (found.get("user") or {}).get("login", "").lower() == me.lower()):
            continue
        pr, why = gh_json(repo, "api", f"repos/{name}/pulls/{found['number']}")
        if not isinstance(pr, dict):
            log(f"WARN {url}: PR discovery failed: {why}")
            continue
        if pr.get("state") == "open":
            author = (pr.get("user") or {}).get("login") or "?"
            url, sha = pr.get("html_url"), (pr.get("head") or {}).get("sha")
            if (not url or not sha or author == me or pr.get("draft")
                    or pr.get("author_association") not in WITH_ACCESS):    # lost since the search
                continue
            what = f"{url} (#{pr.get('number')} by {author}: {pr.get('title')}) at {sha[:12]}"
            seen = state["reviewed"].get(url)
            attempts = 0
            if seen and seen.get("sha") == sha:
                fate = settled(seen, dry_run)
                if fate != "failed":
                    continue
                attempts = seen.get("attempts") or 1
                if reviewed_on_github(url, sha, me):
                    state["reviewed"][url] = {"sha": sha, "run": None, "at": time.time()}
                    continue
                delay = RETRY_BACKOFF[min(attempts - 1, len(RETRY_BACKOFF) - 1)]
                retry_at = seen.setdefault("retry_at", time.time() + delay)
                seen.pop("gave_up", None)  # recover entries written by older installs too
                if time.time() < retry_at:
                    log(f"retry {what} after {time.strftime('%H:%M', time.localtime(retry_at))}")
                    continue
                log(f"WARN the review run {seen.get('run')} for {what} did not finish; launching again")
            elif reviewed_on_github(url, sha, me):
                state["reviewed"][url] = {"sha": sha, "run": None, "at": time.time()}
                continue
            if dry_run:
                log(f"would review {what}")
                continue
            try:
                run_id = launch("--review-pr", url)
            except config.Error as exc:
                log(f"WARN {exc}")
                state["reviewed"][url] = {"sha": sha, "run": None, "at": time.time(),
                                          "attempts": attempts + 1, "error": str(exc),
                                          "retry_at": time.time() + RETRY_BACKOFF[
                                              min(attempts, len(RETRY_BACKOFF) - 1)]}
                continue
            state["reviewed"][url] = {"sha": sha, "run": run_id, "at": time.time(),
                                      "attempts": attempts + 1}
            log(f"review {what} -> {run_id}")


def own_prs(state, me, log):
    """{url: session} for this account's open PRs on repos it does not own.

    Three sources: the runs that opened a PR from a fork (they know which seat to answer to),
    GitHub itself for the ones the user opened by hand, and what was being followed already --
    a PR that has since closed is no longer in the search, and its ending is exactly the news.
    """
    urls = {}
    for run_dir in run_record.run_dirs():
        st = run_record.read_state(run_dir, reuse=True)
        if st and st.get("foreign") and st.get("pr"):
            urls[st["pr"]] = transitions.launched_session(st)
    # /issues?filter=created omits repositories we do not belong to. Search includes PRs
    # opened by hand on those repositories, as well as ones opened by our own runs.
    found, why = pages(config.RUNS, "search/issues?q=is:pr+is:open+author:@me&per_page=100", "items")
    if isinstance(found, list):
        for pr in found:
            url = (pr.get("pull_request") or {}).get("html_url")
            owner = urlsplit(url or "").path.strip("/").split("/")[0]
            if url and owner and owner.lower() != me.lower():
                urls.setdefault(url, None)
    else:
        log(f"WARN authored PR discovery failed: {why}")
    for url, own in state["own"].items():
        if not own.get("done"):
            urls.setdefault(url, own.get("session"))
    return urls


def outgoing(state, me, dry_run, log):
    """This account's PRs on other people's repos: hand on what the maintainer decided, once."""
    for url, session in own_prs(state, me, log).items():
        own = state["own"].setdefault(url, {"decision": None, "done": False})
        if own.get("done"):
            continue
        if session:
            own["session"] = session
        view, why = gh_json(config.RUNS, "pr", "view", url, "--json",
                            "state,reviewDecision,title,number")
        if not isinstance(view, dict):
            log(f"WARN {url}: gh pr view failed: {why}")
            continue
        label = f"PR #{view.get('number')} {view.get('title')}"
        if view.get("state") == "MERGED":
            if say(dry_run, log, f"{label}: merged by the maintainer", url, session, merged=True):
                own["done"] = True
        elif view.get("state") == "CLOSED":
            if say(dry_run, log, f"{label}: closed by the maintainer without a merge", url,
                   session):
                own["done"] = True
        elif (view.get("reviewDecision") == "CHANGES_REQUESTED"
              and own.get("decision") != "CHANGES_REQUESTED"):
            if say(dry_run, log, f"{label}: the maintainer requested changes", url, session):
                own["decision"] = "CHANGES_REQUESTED"
        elif view.get("reviewDecision") and own.get("decision") != view.get("reviewDecision"):
            # the line an earlier decision left unsent in the seat's composer gets its Enter
            # first, or the next tick comes back here (`sent_pending`)
            run_dir, run_state = transitions.run_for_pr(url)
            if dry_run or sent_pending(run_dir, run_state, log):
                own["decision"] = view.get("reviewDecision")
                own["decision_at"] = time.time()


def sent_pending(run_dir, run_state, log):
    """Whether no line ak typed about that run's PR is left unsent in its seat's composer: the
    Enter of one typed and never seen sent (`decision_typed`, the receipt `type_at_prompt`
    hands back) is pressed first (`handback.finish_typed`) and the mark comes off the run; left
    there, it would hold every later line back as the owner's draft."""
    held = (run_state or {}).get("decision_typed")
    if not held:
        return True
    if not handback.finish_typed(transitions.launched_session(run_state), held, log):
        return False
    if run_dir:
        handback.mark_delivery(run_dir, run_state, decision_typed=None)
    return True


def say(dry_run, log, text, url, session, merged=False):
    """Hand the maintainer's decision to its run, and to the seat that opened it while live.

    Never to Discord.  The run learns it first, where the menu and `ak run status` were
    already showing `waiting for the maintainer` -- a seat that cannot be typed into never
    holds that back -- and a live seat is typed the line at its quiet prompt, never into a
    running turn (`type_at_prompt`), exactly as a run's ending is, its mark kept on the run
    (`decision_typed`) so a line typed and never seen sent gets its Enter, not a second copy,
    and is sent (`handback.finish_typed`) before a later decision is typed or a routine merge ends
    the following.  A merge is the exception: routine, recorded on the run and typed into no seat, unless its
    run's seat owes work (`handback.routine_ending`).
    A decision already on the run is not recorded again, so a retry after a failed typing
    tells the seat without recording twice or starting fix runs twice.  True means it has landed everywhere it goes, or that there is nowhere left for it
    to land and following this PR is over; False means the seat is still owed its line and
    the next tick retries it.
    """
    if dry_run:
        log(f"would hand on: {text} ({url})")
        return False
    run_dir, run_state = transitions.run_for_pr(url)
    note = " ".join(text.split())
    if run_dir and not (run_state.get("merge_note") == note
                        and (not merged or run_state.get("merged"))):
        handback.record_decision(run_dir, run_state, text, merged=merged)
        log(f"recorded on run {run_dir.name}: {text}")
    def kept(mark):
        # a line typed and never seen sent gets only its Enter from the next tick
        return not run_dir or handback.mark_delivery(run_dir, run_state, decision_typed=mark)

    held = (run_state or {}).get("decision_typed")

    def finished():
        # an earlier decision's line left unsent in the composer would hold this one, and
        # every later line, back as the owner's draft: it is sent first
        return sent_pending(run_dir, run_state, log)

    def notice():
        line = (f"{text} -- {url}. Nothing was posted to Discord; this is the maintainer's "
                "decision on a PR of ours, for you to act on or not.")
        return (handback.seat_notice(line, run_state, run_dir,
                                    f"run {run_dir.name}: the maintainer decided on its PR.")
                if run_dir else line)

    if merged and (not run_dir or handback.routine_ending(run_state)
                   or handback.ending_rides(run_state)):
        if not finished():
            return False
        if run_dir:
            if not run_state.get("merge_handback"):
                if not handback.finish_typed(transitions.launched_session(run_state),
                                             run_state.get("handback_typed"), log):
                    return False
                # A fresh receipt follows NOT MERGED; a retried decision never resets it.
                handback.mark_delivery(run_dir, run_state, merge_handback=notice(),
                                      handed_back=None, reported=False, handback_pending=None,
                                      handback_note=None, handback_typed=None,
                                      handback_wait_reason=None)
            if handback.owes_ending(run_state):
                handback.announce(run_state, run_dir, log)
        return True
    if session and slept(session):
        return False        # the line is owed it, and the tick reopens it first
    seat = orch.find(config.resolve_session(session)) if session else None
    if seat and not any(seat.get(key) for key in ("exited", "resumable", "restart")):
        line = notice()
        if held and held.get("line", "").removesuffix(REFUSED_TOO) != line and not finished():
            return False
        if not type_at_prompt(seat, line, log, typed=held, receipt=kept):
            return False
        kept(None)
        log(f"told the {seat['name']} seat: {text}")
        return True
    if run_dir:
        return True
    log(f"no live seat and no run for {url}; not followed further: {text}")
    return True


# --- after a merge: the project's live product ----------------------------
# A project's health command follows its deploy for three hours. One break goes back
# to the first failing merge's seat, once, until a later merge passes.

AFTER_MERGE_WINDOW = 3 * 3600  # seconds a merge's live health is followed
HEALTH_TIMEOUT = 30  # a project's live probe must leave time for the rest of the tick
LIVE_INTERVAL = 15  # seconds after a probe ends, so slow probes never overlap; less while a merge is young
REVERT_GRACE = 5 * 60  # a release coming up gets at least five minutes after deployment
REVERT_FAILURES = 3
DISCOVERY_SECONDS = 5  # a tick starts no question about a late deployment after these
_PROBE_KINDS = ("health", "deployed")
REVERT_SCHEMA = "Live health fails; no revert: a schema change cannot be undone by a code revert."
# The spaces str.strip strips beyond ASCII, in UTF-8: those of three bytes, and all of them.
WIDE_SPACE_3 = rb"\xe1\x9a\x80|\xe2\x80[\x80-\x8a\xa8\xa9\xaf]|\xe2\x81\x9f|\xe3\x80\x80"
WIDE_SPACE = rb"\xc2[\x85\xa0]|" + WIDE_SPACE_3
# In UTF-8, as a probe's output is read, malformed bytes as the U+FFFD they decode to: through
# the last line break str.splitlines makes, and through the last character str.strip keeps,
# whose last byte is the last one no space covers.
UP_TO_LAST_BREAK = re.compile(rb"(?s).*(?:[\n\r\v\f\x1c-\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9])")
UP_TO_LAST_TEXT = re.compile(rb"(?s).*(?<!(?=%b).)(?<!(?=%b)..)(?!%b)[^\t-\r\x1c-\x20]"
                             % (WIDE_SPACE, WIDE_SPACE_3, WIDE_SPACE))


@contextmanager
def _wake_probe_menus(scope):
    # The run record stays put. Wake readers only after the activity appears or disappears.
    def wake():
        try:
            marker = config.runs_moved_path()
            # A fast command can start and finish in the same filesystem clock tick.
            stamp = time.time_ns()
            try:
                os.utime(marker, ns=(stamp, stamp))
            except FileNotFoundError:
                marker.touch()
        except run_record.StopRequested:
            raise
        except Exception:
            pass

    try:
        with scope:
            wake()
            yield
    finally:
        wake()


def _merge_origin(directory, st, probes):
    # A restore can replace either directory at the same path during the PR lookup.
    if st.get("run_id") not in (None, ""):
        return None
    if directory in probes:
        return probes[directory]
    repo = Path(st["repo"])
    owner, checkout = directory.stat(), repo.stat()
    live = st.get("live_at")

    def same(current=None, updated=None):
        nonlocal live
        try:
            if not (os.path.samestat(owner, directory.stat()) and os.path.samestat(checkout, repo.stat())):
                return False
        except OSError:
            return False
        if current is not None:
            if live is not None and not run_record.same_timestamp(live, current.get("live_at")):
                return False
            # Keep the first pass, whether another follower recorded it or this one just did.
            live = (updated or current).get("live_at")
        return True

    probes[directory] = same
    return same


def _probe_scope(checked, sha, attempt):
    if not checked or len(checked) < 4 or checked[3] != sha:
        return nullcontext()
    directory = Path(checked[0])
    if attempt is None:
        with suppress(OSError, ValueError):
            if not (directory / "run.json").is_file():
                return activity.scope(directory, checked[2], unrecorded=sha)
        return nullcontext()
    identity = {key: attempt.get(key) for key in ("pid", "finished_at", "interrupted_at")}
    scope = activity.scope(directory, checked[2], merge_sha=sha, **identity)
    try:
        if (checked[2] in _PROBE_KINDS and sha and attempt.get("merge_sha") == sha
                and attempt.get("state") != "stopped" and awaiting_live(attempt)
                and transitions.launched_session(attempt)):
            return _wake_probe_menus(scope)
    except run_record.StopRequested:
        raise
    except Exception:
        pass  # A broken seat must not prevent the probe.
    return scope


def verifying(run_dir, state):
    """The live probe for this merge attempt, if one is running."""
    if not (sha := state.get("merge_sha")):
        return None
    for work in activity.current(run_dir):
        if work.kind not in _PROBE_KINDS:
            continue
        if work.identity.get("merge_sha") == sha and handback.same_attempt(work.identity, state):
            return work
        # A record that appeared since a direct command started is another attempt, even
        # if a clock correction puts its ending before the command.
        if work.identity == {"unrecorded": sha} and state["finished_at"] <= work.started_at:
            try:
                (Path(run_dir) / "run.json").lstat()
            except FileNotFoundError:
                return work
            except (OSError, ValueError):
                pass
    return None


class _StaleProbe(Exception):
    pass


def _legacy_probe_guard(directory, attempt, origin):
    def guard():
        nonlocal origin
        with suppress(OSError):
            if origin and origin():
                current = run_record.read_state(directory, nonblocking=True)
                if _same_delivery(attempt, current) and origin(current):
                    return current
        origin = None  # The scope can unwind back to the original before history runs its guard.
        raise _StaleProbe

    return guard


def health_command(repo, sha, command, checked=None, timeout=HEALTH_TIMEOUT, *, attempt=None, origin=None):
    """A live probe bounded by `timeout` and its last output, without inherited pipes holding
    the tick, leaving a row in history with `checked` where its answer is new (`history.check`):
    no exit where it timed out. A superseded legacy attempt returns None."""
    try:
        receipt = checked
        guard = accept = None
        if checked:
            directory = Path(checked[0])
            # Direct commands have only the directory. Followers pass the attempt that asked,
            # even if a resume has already replaced it on disk.
            if attempt is None:
                attempt = run_record.read_state(directory, nonblocking=True)
            if attempt is not None and attempt.get("run_id") in (None, ""):
                try:
                    origin = origin or _merge_origin(directory, attempt, {})
                except (KeyError, OSError, TypeError, ValueError):
                    raise _StaleProbe
                guard = _legacy_probe_guard(directory, attempt, origin)
                guard()
                # A conflict at either end disqualifies the receipt, never the probe.
                matched = (len(checked) >= 4 and checked[3] == sha == run_record.merge_sha(attempt)
                           and Path(repo) == Path(attempt["repo"])
                           and history.merge_matches(directory.name, guard))

                def accept(db):
                    return matched and history.merge_matches(directory.name, guard, db)
            elif attempt is not None and attempt.get("run_id") != directory.name:
                receipt = None
        with tempfile.TemporaryFile() as output, history.check(
                receipt, command, time.time(), changes=True, guard=guard, accept=accept) as ended:
            with _probe_scope(checked, sha, attempt):
                if guard:
                    guard()
                proc = subprocess.Popen(["bash", "-c", command], cwd=repo,
                                        env={**os.environ, "AK_MERGE_SHA": sha},
                                        stdin=subprocess.DEVNULL, stdout=output,
                                        stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    reaped = box.reaped(proc.pid, timeout)
                finally:
                    # Even a shell that exited can have left children in its process group.
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                timed_out = reaped is None
                if reaped := reaped or box.reaped(proc.pid, 1):
                    proc.returncode = os.waitstatus_to_exitcode(reaped[1])
                    ended.update(reaped[2])
                if guard:
                    guard()
            ended["exit"] = None if timed_out else proc.returncode
            size = output.seek(0, os.SEEK_END)
            start = max(0, size - 4096)
            if start:
                # A last line begun before the window is read from its beginning, which says why.
                with mmap.mmap(output.fileno(), 0, access=mmap.ACCESS_READ) as whole:
                    if last := UP_TO_LAST_TEXT.match(whole):
                        line = UP_TO_LAST_BREAK.match(whole, 0, last.end())
                        start = min(start, line.end() if line else 0)
            # The window decodes as the whole output does: a character it begins inside starts at
            # most 3 bytes before it, and one it cuts off is held back unless the output ends.
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            output.seek(max(0, start - 3))
            decoder.decode(output.read(min(start, 3)))
            text = decoder.decode(output.read(4096), final=output.tell() == size)
            tail = "\n".join(text.rstrip().splitlines()[-10:])
            if timed_out:
                tail += f"\ntimed out after {timeout}s"
            return not timed_out and proc.returncode == 0, tail.strip()
    except _StaleProbe:
        return None
    except OSError as exc:
        return False, str(exc)


def awaiting_live(state, now=None):
    """A merged run whose project proves itself live (`health:`) and has not yet: ak's own
    probe, followed until it passes, so its seat has nothing to do but wait on it -- the stop
    hook lets the turn end on it and the seat's ladder reads it as working. Whether the project
    proves itself is the one record the merge left (`merge_record`) and health followers keep until it
    passes (`after_merge_health`); nothing is read again here."""
    now = time.time() if now is None else now
    finished = state.get("finished_at")
    if (not state.get("merged") or state.get("live_at") or not state.get("repo")
            or not run_record.finite_number(finished)
            or not 0 <= now - finished <= AFTER_MERGE_WINDOW):
        return False
    # A damaged non-dict `health` cannot be awaited for display, though monitoring keeps it unknown.
    health = state.get("health")
    return isinstance(health, dict) and bool(health.get("command"))


def live_path(repo, kind):
    """The "lock" a run of `repo`'s project is handed over and its live follower ends under, the
    "follower" lock it holds for life, and the "runs" handed to it: one follower a project, as
    each has its merges' settings (`config.repo_env`), which no other's may have."""
    return config.RUNS / f".live-{Path(repo).name}.{kind}"


def live_lock(repo, kind, wait=True):
    """That lock, held till closed or its process ends; None where it is held and `wait` false."""
    lock = os.open(live_path(repo, kind), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        return lock
    except BlockingIOError:
        os.close(lock)


def live_runs(repo, handed=None):
    """Under the live lock, the runs handed to the follower that it has yet to take, `handed`
    added, else all taken; written whole, so a writer stopped anywhere leaves the list it found."""
    path = live_path(repo, "runs")
    runs = path.read_text().splitlines() if path.exists() else []
    if handed:
        orch.replace_file(path, "\n".join([*runs, handed]).encode())
    else:
        path.unlink(missing_ok=True)
    return runs


def start_go_live(run_dir, state):
    """Only ak's merges wake its install. The run can be pinned to any version."""
    from .deliver import remote_key
    live = update.agentkit_dir()
    ak = live / "bin" / "ak"
    if (config.HOME != Path.home() / ".agentkit" or run_dir.parent != config.HOME / config.PLACES["RUNS"]
            or config.server_alias() or not ak.is_file()):
        return

    def origin(repo):
        return remote_key(gitcall.git(repo, "remote", "get-url", "origin"))

    pr = after_merge_repo(state.get("pr") or state.get("review_pr"))
    key = pr[3] if pr else state.get("repo") and origin(state["repo"])
    if not key or key != origin(live):
        return
    # Don't wait for the manager to confirm the start. A lost start costs one tick.
    cmd, env = orch.detached_in_slice(
        [sys.executable, str(ak), "watch", "--go-live"], f"agentkit-go-live-{time.time_ns()}",
        {**_tick_env(), "AK_RUN_DEPTH": "0"}, log_path())
    with log_path().open("a") as out:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         cwd=Path.home(), start_new_session=True, env=env)


def start_live_probe(run_dir):
    """Hand this merge to its project's live follower (`live_follower`), started where none holds
    the follower lock; a missed start leaves the tick as backstop."""
    if not (repo := (run_record.read_state(run_dir) or {}).get("repo")):
        return  # no project, so nothing proves it live (`awaiting_live`)
    env = config.child_env()
    for key in (worker.RUN_MARKER, "AK_PARENT_RUN", "AK_RUN_LOG", "AK_RUN_ROLE",
                config.JOB_DIR_ENV, config.SESSION_ENV, config.UNATTENDED_ENV):
        env.pop(key, None)
    env["AK_RUN_DEPTH"] = "0"
    try:
        with os.fdopen(live_lock(repo, "lock")):
            if (follower := live_lock(repo, "follower", wait=False)) is None:
                live_runs(repo, run_dir.name)     # the live follower takes it at its next look
                return
            with os.fdopen(follower):   # on its stdin, held from its fork (`live_follower`)
                orch.start_in_slice(
                    [sys.executable, str(versions.installed_ak()), "watch", "--live", run_dir.name],
                    f"agentkit-live-{run_dir.name}-{time.time_ns()}", env, run_dir / "live.log",
                    target_slice=orch.run_slice_name(), stdin=follower,
                    properties=("-p", f"CPUWeight={host.CPU_WEIGHT_MAX}"))
    except (OSError, config.Error):
        pass  # the tick still follows it


def inherited_lock(path):
    """Move a lock handed over on stdin off it, so no child keeps it."""
    with suppress(OSError):
        if os.path.samestat(os.fstat(0), os.stat(path)):
            with open(os.devnull) as null:
                lock = os.dup(0)
                os.dup2(null.fileno(), 0)
                return lock


def live_follower(run):
    """`ak watch --live RUN`: hand that run to its project's one live follower, this process where
    no other holds the follower lock, freed with it: a process per merge held 6.4 GB of a 15 GB
    host (6 Nov 2026).  Each run on a thread of its own, so a slow probe moves no other's times."""
    if not (repo := (run_record.read_state(config.RUNS / run) or {}).get("repo")):
        return 0    # no project, so nothing proves it live (`awaiting_live`)
    follower = inherited_lock(live_path(repo, "follower"))
    following, runs, census = [], [run], Census()
    while True:
        live = live_lock(repo, "lock")
        follower = live_lock(repo, "follower", wait=False) if follower is None else follower
        if follower is None:
            live_runs(repo, run)    # an older run process started this one for its merge
            os.close(live)
            return 0
        # daemons, so a loop that fails ends the process and frees its lock for the next follower
        started = [threading.Thread(target=follow_live, args=(config.RUNS / name, census),
                                    daemon=True)
                   for name in [*runs, *live_runs(repo)]]
        following, runs = [thread for thread in following if thread.is_alive()] + started, []
        if not following:
            # the live lock held till this process is gone, so the next follower starts after it
            os.close(follower)
            return 0
        os.close(live)
        for thread in started:
            thread.start()
        time.sleep(1)   # what a run handed over waits at most for its follow to start


class Census:
    """Runs that may still be going, shared by a live follower's threads:
    read when an ask first iterates it, so a run not yet live reads none, and taken by every ask
    within a LIVE_INTERVAL of that read; past it, one thread reads again while the others wait
    for it.  One read took a follower from 37 to 198 MB and 3 s of CPU, and a read for each ask
    grew with the square of the runs followed: 27 waited to go live on one seat on 6 Nov 2026.

    A run going at that read is read again at each ask, from its file only once it changed: an
    ask decides from its seat's other runs going (`handback.ends_wait`), and one taken for going
    after it ended would settle a notice as routine that its seat was owed.  One started since
    only tells its seat sooner."""

    def __init__(self):
        self.lock, self.at, self.records = threading.Lock(), None, []

    def _read(self):
        select = run_record.matching_or_snapshot if self.at is None else run_record.matching
        # Keep only the directory of a going run. Even if its old retry window expires
        # before the next ask, the run on disk may already be queued again.
        return [(directory, None if transitions.going(state) else state)
                for directory, state in select(transitions.may_be_going)]

    def __iter__(self):
        with self.lock:
            now = time.time()
            if self.at is None or not 0 <= now - self.at < LIVE_INTERVAL:  # clock set back too
                self.at, self.records = now, self._read()
            records = self.records
        for directory, state in records:
            if state is None or transitions.going(state):
                state = run_record.read_matching(directory, transitions.may_be_going)
            if state is not None:
                yield directory, state


def follow_live(run_dir, records=None):
    """One follower per run, bounded by the same window and probe timeout as the tick; its asks
    read `records`, its follower's `Census`, else look for going runs each time.

    Health and its notice run here; updating agentkit's live checkout remains the tick's go_live.
    """
    with (run_dir / "live.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        began = time.time()
        while True:
            st, now = run_record.read_state(run_dir), time.time()
            if not st:
                return 0
            finished = st.get("finished_at")
            ready = finished is not None
            if ready and not run_record.finite_number(finished):
                return 0
            delivering = (ready and handback.live_owed(st, records)
                          and not handback.rides(st, records))
            if not (awaiting_live(st if ready else {**st, "finished_at": began}, now)
                    or delivering and 0 <= now - finished <= AFTER_MERGE_WINDOW):
                return 0
            if not ready:
                # A merge precedes its ending; delivery must see that stable attempt.
                time.sleep(0.1)
                continue
            probes = {"clock": (now, now)}
            sha = _lookup_merge(run_dir, st, print, probes)
            if sha:
                health = after_merge_health(run_dir, st, st.get("repo"), sha, st.get("pr"),
                                            now, False, print, probes, records)
                if health and health[0] == "passed":
                    if handback.carries_live(st, records):
                        handback.announce(st, run_dir, print, records=records)
                    if not handback.live_owed(st, records) or handback.rides(st, records):
                        return 0
            # Until it is live, the next look comes a tenth of the wait so far later, or as long as
            # this one took where that is more: 15 s was a sixth of the time from approval to
            # live (29 Dec 2026).
            ended = time.time()
            time.sleep(LIVE_INTERVAL if st.get("live_at") else
                       min(LIVE_INTERVAL, max(3, ended - now, (ended - began) / 10)))


def merge_record(repo, sha, pr_url=None):
    """What a merge leaves on its run's record beside `merged`, the one record the tick
    (`after_merge_health`) and the seat's word (`awaiting_live`) read: the `health:` the
    commit `sha` declares, `{}` where it declares none, and its `deployed:` command, else None.
    Read in `repo`, else from the PR's repository on GitHub where `pr_url` names one; nothing
    where neither holds the commit, and the tick asks again."""
    from . import run
    if not sha:
        return {}
    if repo and run.git_out(repo, "cat-file", "-e", f"{sha}^{{commit}}")[0] == 0:
        command = gitcall.declared_at(repo, sha, "health")
        deployed = gitcall.declared_at(repo, sha, "deployed")
    else:
        # The merge may exist only on GitHub; discovering health must not depend on origin.
        parsed = after_merge_repo(pr_url)
        if not parsed:
            return {}
        owner, name, host, _ = parsed
        api = ("api",) if host == "github.com" else ("api", "--hostname", host)
        data, _ = gh_json(config.RUNS, *api,
                          f"repos/{owner}/{name}/contents/AGENTS.md?ref={sha}",
                          timeout=HEALTH_TIMEOUT)
        if not (isinstance(data, dict) and data.get("encoding") == "base64"):
            return {}
        text = base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        command = gitcall.front_value(text, "health")
        deployed = gitcall.front_value(text, "deployed")
    return {"health": {"command": command} if command else {}, "deployed": deployed}


def after_merge_window(st, now):
    """A late deployment still gets its own observation window."""
    finished = st.get("finished_at")
    if not run_record.finite_number(finished):
        return False
    deployed = st.get("deployed_at")
    anchor = max(finished, deployed) if run_record.finite_number(deployed) else finished
    return now - anchor < AFTER_MERGE_WINDOW


def _same_delivery(st, current, lookup=None):
    sha = run_record.merge_sha(st)
    return (current is not None and handback.same_attempt(st, current)
            and all(st.get(key) == current.get(key) for key in (
                "run_id", "process_identity", "merged", "repo", "pr", "delivery_sha"))
            and after_merge_target(st) == after_merge_target(current)
            and run_record.merge_sha(current) in (sha, lookup or sha))


def _record_merge(run_dir, st, apply, *, lookup=None, origin=None):
    """A restore can replace even the directory holding the recovery lock. Decide and
    apply the result on the record the write lock covers, keeping concurrent marks."""
    updated = None

    def onto(current):
        nonlocal updated
        if not _same_delivery(st, current, lookup):
            return None
        result = current.copy()
        apply(result)
        if origin and not origin(current, result):
            return None
        updated = result
        return updated if updated != current else None

    try:
        with run_record.recovery_lock(run_dir):
            run_record._write_state(run_dir, st, onto=onto)
    except (FileNotFoundError, NotADirectoryError):
        if not origin:
            raise
        return False
    if updated is None:
        return False
    st.clear()
    st.update(updated)
    return True


def _lookup_merge(run_dir, st, log, probes, verdict=None):
    try:
        if (origin := _merge_origin(run_dir, st, probes)) and not origin():
            return None
    except (KeyError, OSError, TypeError, ValueError):
        return None
    return after_merge_sha(st.get("pr"), st, log, verdict=verdict)


def _record_merge_lookup(run_dir, st, sha, origin, found=None):
    # The follower may have confirmed this very commit or recorded a probe during
    # the last lookup in the window. Keep its results and fill only what it missed.
    def fill(current):
        current["merge_sha"] = sha
        if found:
            current.setdefault("deployed", found["deployed"])
            if not current.get("live_at") or current["deployed"]:
                current.setdefault("health", found["health"])

    return _record_merge(run_dir, st, fill, lookup=sha, origin=origin)


def _probe_key(key, st, sha, kind):
    # The same GitHub merge can be checked in different working directories.
    command = st["health"]["command"] if kind == "health" else run_record.text(st, "deployed")
    return key, run_record.text(st, "repo"), sha, kind, command


def after_merge_deployed(run_dir, st, key, sha, now, probes):
    """Stamp completion so slow probes leave the full startup grace. Return None if superseded."""
    origin = _merge_origin(run_dir, st, probes)
    probe = _probe_key(key, st, sha, "deployed")
    if probe not in probes:
        started, epoch = probes.setdefault("clock", (time.time(), now))
        answer = health_command(st["repo"], sha, st["deployed"],
                                checked=(run_dir, None, "deployed", sha), attempt=st, origin=origin)
        if answer is None:
            return None
        probes[probe] = answer
        probes[(*probe, "at")] = epoch + (time.time() - started)

    def stamp(current):
        current["deployed_passed"], current["deployed_asked"] = probes[probe][0], now
        if current["deployed_passed"] and not run_record.finite_number(current.get("deployed_at")):
            current["deployed_at"] = probes.get((*probe, "at"), now)

    return probes[probe][0] if _record_merge(run_dir, st, stamp, origin=origin) else None


def _update_merge_history(run_dir, st, origin, log, **fields):
    if origin:
        guard = _legacy_probe_guard(run_dir, st, origin)
        accept = functools.partial(history.merge_matches, run_dir.name, guard)
        try:
            history.update_run(run_dir.name, log=log, accept=accept, **fields)
        except _StaleProbe:
            return False
    elif st.get("run_id") == run_dir.name:
        history.update_run(run_dir.name, log=log, **fields)
    return True


def after_merge_health(run_dir, st, key, sha, pr_url, now, dry_run, log, probes, records=None):
    """Keep the merge commit `sha` on the run and its history row, for the next tick and the
    scoreboard; then follow the merge's declaration in its original checkout. A project with
    `deployed:` stays under observation after its first healthy pass, for a possible revert."""
    # A pass during the PR lookup can clear health before we learn the release needs monitoring.
    discover = not st.get("live_at") or st.get("deployed")
    if not dry_run:
        origin = _merge_origin(run_dir, st, probes)
        if (origin or st.get("merge_sha") != sha) and not _record_merge_lookup(run_dir, st, sha, origin):
            return "unknown", None, None
        # every tick: history swallows a write that failed, and the next tick repeats it
        if not _update_merge_history(run_dir, st, origin, log, merge_sha=sha):
            return "unknown", None, None
    inside = after_merge_window(st, now)
    if (discover and ("health" not in st or "deployed" not in st)
            and inside and st.get("repo")):
        # a merge that could not read its commit, or one recorded before merges did: the
        # commit it delivered decides, as it would have there, recorded once for both readers
        found = merge_record(st["repo"], st.get("delivery_sha") or sha, pr_url)
        if dry_run:
            for name, value in found.items():
                st.setdefault(name, value)
        elif not _record_merge_lookup(run_dir, st, sha, origin, found):
            return "unknown", None, None
    health = st.get("health") or {}
    command = health.get("command")
    if not st.get("live_at") or st.get("deployed") and command and (inside or "output" in health):
        if not command:
            return None
        if inside:
            if dry_run:
                log(f"would check run {run_dir.name}'s live product: {command}")
                return "pending", None, None
            probe = _probe_key(key, st, sha, "health")
            if probe not in probes:
                began = time.time()
                started, epoch = probes.setdefault("clock", (began, now))
                answer = health_command(st["repo"], sha, command,
                                        checked=(run_dir, None, "health", sha), attempt=st, origin=origin)
                if answer is None:
                    return "unknown", None, None
                probes[probe] = answer
                if answer[0]:
                    # Stamp completion of the passing health proof, never earlier than its start.
                    probes[(*probe, "at")] = epoch + max(0, began - started, time.time() - started)
            passed, output = probes[probe]
            deployed = st.get("deployed")
            if deployed and after_merge_deployed(run_dir, st, key, sha, now, probes) is None:
                return "unknown", None, None

            def observe(current):
                if deployed:
                    current["health_failures"] = (min(REVERT_FAILURES, current.get("health_failures", 0) + 1)
                                                  if not passed and current["deployed_passed"] else 0)
                if passed or current.get("live_at") and not deployed:
                    if "live_at" not in current or origin and current["live_at"] is None:
                        current["live_at"] = probes.get((*probe, "at"), now)
                    if deployed:
                        current["health"] = {"command": command}
                    else:
                        current.pop("health", None)
                else:
                    current["health"] = {"command": command, "output": output}

            if not _record_merge(run_dir, st, observe, origin=origin):
                return "unknown", None, None
            if not st.get("live_at") or deployed and not passed:
                return "pending", None, None
        else:
            observed = "output" in health
            if not dry_run:
                # Discover a late deployment once even unobserved, so it opens a fresh window.
                if st.get("deployed") and (observed or not run_record.finite_number(st.get("deployed_at"))):
                    if after_merge_deployed(run_dir, st, key, sha, now, probes) is None:
                        return "unknown", None, None
                # The follower may have recorded a probe since this run was read: the record as it
                # stands decides, and only while it is still this attempt's and merge's.
                current = run_record.read_state(run_dir)
                if not _same_delivery(st, current) or origin and not origin(current):
                    return "unknown", None, None
                st.clear()
                st.update(current)
                if st.get("live_at") and st.get("health") == (
                        {"command": command} if st.get("deployed") else None):
                    return live_passed(run_dir, st, now, log, records, origin)  # what a pass leaves
                health = st.get("health") or {}
                if health.get("command") != command or ("output" in health) != observed:
                    # Gone, another command's, a red gone without a pass, or a first red that the
                    # next tick's own sample tells: none tells for or against this release now.
                    return "unknown", None, None
            if not observed:
                # Never synthesize a failure without an observed failed probe.
                return None
            # One typed line: a line break would reach the seat as Enter and send half of it.
            output = health.get("output") or "command exited nonzero without output"
            deployment = []
            if st.get("deployed"):
                deployment = ["this merge is live and its health fails" if st.get("deployed_passed")
                              else "the live product does not run this merge yet"]
            return "failed", f"health: {command}", "; ".join(
                [pr_url, *deployment, *(part for part in output.splitlines() if part.strip())])
    if dry_run:
        if not st.get("live_notified"):
            log(f"would tell its launching seat: {handback.live_sentence(st, run_dir)}")
        return "passed", None, None
    return live_passed(run_dir, st, now, log, records, origin)


def live_passed(run_dir, st, now, log, records, origin):
    """The tick and the detached follower deliver a pass under the same delivery lock."""
    if not _update_merge_history(run_dir, st, origin, log, live_at=st["live_at"]):
        return "unknown", None, None
    # A prompt may have carried the notice since this tick read the run. The deciding,
    # typing and mark share its delivery lock, so either path tells it once.
    with handback.delivery_lock(run_dir):
        def same_live(current):
            return (_same_delivery(st, current) and bool(current.get("live_at"))
                    and run_record.same_timestamp(st.get("live_at"), current.get("live_at"))
                    and not current.get("live_notified"))

        current = run_record.read_state(run_dir)
        if not same_live(current):
            return "passed", None, None
        st.clear()
        st.update(current)

        def mark_live(**marks):
            return handback.mark_delivery(run_dir, st, only_if=same_live, **marks)

        session = transitions.launched_session(st)
        if not handback.live_owed(st, records):
            # no move waits on this and no prompt context carries it, or no work is owed:
            # recorded, never typed, and a line an earlier pass typed and never saw sent is sent
            if (handback.finish_typed(session, st.get("live_typed"), log)
                    and mark_live(live_notified=now, live_typed=None,
                                  live_note=handback.ROUTINE_NOTE)):
                log(f"{handback.live_sentence(st, run_dir)} Recorded, not typed")
            return "passed", None, None
        if (handback.carries_live(st, records)
                or not st.get("live_typed") and handback.rides(st, records)):
            # its ending, still to be said, carries it, or it rides on the seat's next prompt
            # (`handback.riding`)
            return "passed", None, None
        seat = orch.find(session)
        if after_merge_live(seat):
            def kept(mark):
                return mark_live(live_typed=mark)

            line = handback.live_line(st, run_dir)
            if type_at_prompt(seat, line, log, typed=st.get("live_typed"), receipt=kept):
                mark_live(live_notified=now, live_typed=None)
                log(f"told the {seat['name']} seat: {line}")
    return "passed", None, None


def after_merge_line(check, target, url):
    """A target break's whole notice; its first sentence stands alone for `handback.not_live_line`."""
    return f"{check} failed on {target} after this merge. {url}. Fix the target."


def after_merge_repo(pr_url):
    """(owner, repo, host, key) for that PR URL, or None when it names no repository."""
    try:
        pr = urlsplit(pr_url or "")
    except ValueError:
        return None
    match = re.fullmatch(r"/([^/\s]+)/([^/\s]+)/pull/(\d+)/?", pr.path or "")
    if (not match or pr.scheme != "https" or not pr.hostname or pr.username
            or pr.query or pr.fragment):
        return None
    owner, repo, _ = match.groups()
    host = pr.netloc
    return owner, repo, host, f"{host}/{owner}/{repo}".lower()


def after_merge_target(run_state):
    """The branch the run merged into, short: `origin/main` is `main` on the line."""
    target = run_state.get("target") or run_state.get("base") or "main"
    if not isinstance(target, str) or not target:
        return "main"
    return target.removeprefix("origin/") or "main"


def _full_oid(value):
    return (isinstance(value, str)
            and bool(re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value))
            and bool(value.strip("0")))


def _branch_name(value):
    if (not isinstance(value, str) or not value or value == "HEAD"
            or value.startswith(("-", "/")) or value.endswith(("/", "."))
            or "//" in value or ".." in value or "@{" in value
            or any(ord(c) <= 0x20 or ord(c) == 0x7f or c in "~^:?*[\\" for c in value)):
        return False
    return not any(part.startswith(".") or part.endswith(".lock") for part in value.split("/"))


def after_merge_sha(pr_url, run_state, log, *, verdict=None):
    """The merge commit to follow: the record's own, else the PR's on GitHub, else None.

    A pending delivery (`delivery_sha` without `merge_sha`) only accepts a full nonzero commit OID
    when GitHub reports `MERGED` for that exact head and `after_merge_target`. A `gh` that cannot
    confirm costs this tick for this run, never a notice: the next tick asks again.
    """
    if sha := run_record.merge_sha(run_state):
        return sha
    delivery = run_record.text(run_state, "delivery_sha")
    delivery = delivery.strip() if delivery else None
    fields = "mergeCommit,state,headRefOid,baseRefName" if delivery else "mergeCommit"
    data, why = gh_json(config.RUNS, "pr", "view", pr_url, "--json", fields)
    oid = None
    if isinstance(data, dict) and isinstance(data.get("mergeCommit"), dict):
        oid = data["mergeCommit"].get("oid")
    if delivery:
        if isinstance(data, dict) and not why:
            state, head, base = data.get("state"), data.get("headRefOid"), data.get("baseRefName")
            target = after_merge_target(run_state)
            if state == "MERGED" and head == delivery and base == target and _full_oid(oid):
                return oid
            if verdict is not None:
                if state == "OPEN":
                    verdict.append("pending")
                elif state == "CLOSED" or (
                        state == "MERGED" and _full_oid(head) and _branch_name(base)
                        and (head != delivery or base != target)):
                    verdict.append("ignored")
            return None
    elif isinstance(oid, str) and oid.strip():
        return oid.strip()
    log(f"WARN {pr_url}: cannot read its merge commit: {' '.join((why or '').split())[:160]}")
    return None


def after_merge_live(seat):
    """Whether that seat is up to be typed into: what `say` asks before it types."""
    return bool(seat) and not any(seat.get(key) for key in ("exited", "resumable", "restart"))


def after_merge_fallback(repo_key):
    """The newest live seat not paused whose runs merged into that repository, or None.

    Newest by the seat's own birth, by name where two share it: the seat most likely
    to still be working the repository the target broke in.
    """
    try:
        seats = orch.sessions()
    except (config.Error, OSError, ValueError, AttributeError):
        return None
    live = {}
    for seat in seats:
        if not after_merge_live(seat):
            continue
        name = seat.get("name")
        if not isinstance(name, str) or not name:
            continue
        try:
            name = config.resolve_session(name)
        except (config.Error, OSError):
            pass
        if not config.paused(name):
            live[name] = seat
    if not live:
        return None
    try:
        directories = run_record.run_dirs()
    except OSError:
        return None
    qualified = set()
    for run_dir in directories:
        st = run_record.read_state(run_dir)
        if not st or not st.get("merged") or not st.get("pr"):
            continue
        try:
            seat_name = transitions.launched_session(st)
        except config.Error:
            continue
        if seat_name not in live:
            continue
        parsed = after_merge_repo(st.get("pr"))
        if parsed and parsed[3] == repo_key:
            qualified.add(seat_name)
    if not qualified:
        return None

    def age(name):
        created = live[name].get("created")
        return (created if isinstance(created, (int, float)) and not isinstance(created, bool)
                else 0)

    return live[max(qualified, key=lambda name: (age(name), name))]


def after_merge_deliver(run_dir, run_state, repo_key, line, log, cfg=None, typed=None,
                        receipt=lambda mark: None):
    """Type that target break into its seat, else the newest live one on the same repo.

    As a finished run is: only at its prompt, so a turn in flight means the next tick
    tries again, and with the composer's mark kept across retries, so a line whose Enter
    did not land is entered there and never typed a second time, into it or another seat.
    The seat's name when the line was told, else None.
    """
    if run_dir is not None:
        run_dir.mkdir(parents=True, exist_ok=True)
    with handback.delivery_lock(run_dir) if run_dir is not None else nullcontext():
        state = run_record.read_state(run_dir) if run_dir is not None else None
        if run_dir is not None:
            line = handback.not_live_line(line, run_dir)
        seat = after_merge_seat(run_state, repo_key, typed)
        if seat is None or not type_at_prompt(seat, line, log, cfg=cfg, typed=typed, receipt=receipt):
            return None
        if state and state.get("merged"):
            try:
                handback.mark_delivery(run_dir, state, merge_seat=seat["name"], handed_back=time.time(),
                                      reported=True, handback_pending=None, handback_typed=None,
                                      handback_note=None, handback_wait_reason=None)
            except FileNotFoundError:
                if run_dir.exists():   # only an archived run can lose its mark
                    raise
        return seat["name"]


def after_merge_seat(run_state, repo_key, typed):
    """The seat an after-merge notice goes to: the one its line was typed into (`typed`, the
    mark naming it by its `created`) while that is live, else its own when live (none while it
    is `slept`) and not paused, else the fallback."""
    marked = typed.get("seat") if isinstance(typed, dict) else None
    if marked is not None:
        try:
            seat = next((s for s in orch.sessions() if s.get("created") == marked), None)
        except (config.Error, OSError, ValueError, AttributeError):
            return None     # the seat holding the line cannot be told from another: next pass
        if after_merge_live(seat):
            return seat
    try:
        session = transitions.launched_session(run_state)
    except config.Error:
        session = None
    if session and not config.paused(session):
        if slept(session):
            return None     # the notice is owed it, and the tick reopens it first
        try:
            seat = orch.find(session)
        except (config.Error, OSError, ValueError, AttributeError):
            seat = None
        if after_merge_live(seat):
            return seat
    return after_merge_fallback(repo_key)


def broke_after_merge(run_id, log):
    """The merged change a break was handed back to broke its live health: written on its
    history row once, as the break is told, so the scoreboard counts what got past review and
    landing."""
    from . import history
    history.update_run(run_id, broke_after_merge="health", log=log)


def after_merge_revert(statuses, probes, key, now, dry_run, log):
    """Only the newest merge whose deployment passes now may undo a broken live release, and
    none at or past a merge of unknown health: its record may not be its own, nor its
    deployment check tell which release is live.  Newer merges are asked only once a release that
    failed often enough has answered in this tick that it is live: a silent site is asked nothing."""
    if dry_run or not any(st.get("health_failures", 0) >= REVERT_FAILURES
                          and probes.get(_probe_key(key, st, sha, "deployed"), (False,))[0]
                          for _, _, _, st, sha, *_ in statuses):
        return None
    for release in reversed(statuses):
        _, _, directory, st, sha, pr_url, verdict, _, _ = release
        if verdict == "unknown":
            return None
        if not sha or not st.get("deployed"):
            continue
        deployed = after_merge_deployed(directory, st, key, sha, now, probes)
        if deployed is None:
            return None
        if deployed:
            break
    else:
        return None
    deployed_at = st.get("deployed_at")
    if (st.get("health_failures", 0) < REVERT_FAILURES
            or not run_record.finite_number(deployed_at) or now - deployed_at < REVERT_GRACE):
        return None
    if gitcall.git_out(st["repo"], "cat-file", "-e", f"{sha}^")[0]:
        depth = ("--deepen=1",) if gitcall.git(st["repo"], "rev-parse", "--is-shallow-repository") == "true" else ()
        code, why = gitcall.fetch(st["repo"], "--no-tags", *depth, "origin", sha)
        if code:
            owner, repo, host, _ = after_merge_repo(pr_url)
            code, why = gitcall.fetch(st["repo"], "--no-tags", *depth, f"https://{host}/{owner}/{repo}.git", sha)
        if code:
            log(f"WARN cannot fetch run {directory.name}'s release for a revert: "
                f"{gitcall.fetch_diagnostic(why)}")
            return None
    code, paths = gitcall.git_out(st["repo"], "diff", "--name-only", "--no-renames", "-z",
                                  f"{sha}^", sha)
    if code:
        log(f"WARN cannot inspect run {directory.name}'s release for a revert: {paths}")
        return None
    if any(map(change_rules.schema, filter(None, paths.split("\0")))):
        return release, REVERT_SCHEMA
    code, parents = gitcall.git_out(st["repo"], "rev-list", "--parents", "-n", "1", sha)
    if code:
        return None
    command = f"git revert {'-m 1 ' if len(parents.split()) > 2 else ''}{sha}"
    name = handback.start_followups({**st, "target": after_merge_target(st)}, directory, log,
                                   repair={"revert": sha, "sha": sha, "command": command,
                                           "text": f"Revert the broken live release from run {directory.name} "
                                                   f"with `{command}`. Make no other changes; "
                                                   "review and land through the normal line.",
                                           "check": f"tree=$(git merge-tree --write-tree --merge-base={sha} "
                                                    f"HEAD^ {sha}^) && "
                                                    'test "$(git rev-parse HEAD^{tree})" = "$tree"'})
    if name:
        return release, f"Live health fails; revert run {name}."
    return None


def discover_deployments(projects, probes, now, log):
    """Ask merges past their window whether they are live by now, so a late one is followed again
    (`after_merge_window`): only those newer than every merge seen deployed.  The project, then the
    merge, asked longest ago goes first, for DISCOVERY_SECONDS in all: asking every merge on record
    of a site out of reach held one tick for 4.4 hours."""
    waiting = []
    for key, statuses in projects.items():
        merges = []
        for _, _, directory, st, sha, _, verdict, _, _ in reversed(statuses):
            if run_record.finite_number(st.get("deployed_at")):
                break
            if (sha and st.get("deployed") and verdict != "unknown"
                    and _probe_key(key, st, sha, "deployed") not in probes):
                asked = st.get("deployed_asked")
                merges.append((asked if run_record.finite_number(asked) else 0, directory, st, sha))
        if merges:
            waiting.append((max(asked for asked, *_ in merges), key, merges))
    until = time.monotonic() + DISCOVERY_SECONDS
    for _, key, merges in sorted(waiting, key=lambda project: project[:2]):
        for _, directory, st, sha in sorted(merges, key=lambda merge: merge[0]):
            if time.monotonic() >= until:
                return
            try:
                if after_merge_deployed(directory, st, key, sha, now, probes):
                    break
            except PASS_ERRORS as exc:
                log(f"WARN run {directory.name}'s deployment could not be asked: {exc}")


def undone_line(run_dir, run_state, mark, *, save=True):
    """One line for a reverted run's seat: which change, and which run took it back out."""
    title = " ".join((run_state.get("title") or "").split())
    short, run_id = str(mark.get("commit") or "")[:12], run_state.get("run_id") or run_dir.name
    what = f"{title} ({short}, run {run_id})" if title else f"Commit {short} (run {run_id})"
    target, by = mark.get("target") or after_merge_target(run_state), str(mark.get("by") or "")
    by_title = " ".join((mark.get("title") or "").split()).rstrip(".")
    who = f"run {by}, {by_title}" if by_title else f"run {by}"
    line = f"{what} was taken back out of {target} by {who}. Decide the next step."
    brief = f"Commit {short} (run {run_id}) was taken back out of {target} by run {by}."
    return handback.seat_notice(line, {}, run_dir, brief, save=save)


def _tell_undone(run_dir, st, dry_run, log, now):
    """Tell a reverted run's seat once, at its prompt, falling back as after-merge breaks do."""
    def pending(mark):
        return (isinstance(mark, dict) and mark.get("notified") in (None, False, "")
                and isinstance(mark.get("by"), str) and bool(mark["by"])
                and isinstance(mark.get("commit"), str) and bool(mark["commit"]))

    mark = st.get("undone")
    if not pending(mark):
        return
    if dry_run:
        log(f"would tell {run_dir.name}'s seat: {undone_line(run_dir, st, mark, save=False)}")
        return
    if not (run_dir / "run.json").is_file():
        return
    with handback.delivery_lock(run_dir):
        current = run_record.read_state(run_dir)
        if not current or not handback.same_attempt(st, current) or not pending(mark := current.get("undone")):
            return
        line = undone_line(run_dir, current, mark)
        repo_key = (after_merge_repo(current.get("pr")) or (None,) * 4)[3]
        seat = after_merge_deliver(
            None, current, repo_key, line, log, typed=mark.get("typed"),
            receipt=lambda m: handback.mark_delivery(run_dir, current, undone={**mark, "typed": m}))
        if seat:
            handback.mark_delivery(run_dir, current, undone={**mark, "notified": now, "typed": None})
            log(f"told the {seat} seat: {line}")
        st.clear()
        st.update(current)


def _detach_record(state):
    """Copy a record's JSON containers iteratively so shared reads stay read-only at any depth."""
    root = state.copy()
    stack = [root]
    while stack:
        box = stack.pop()
        for key, value in box.items() if isinstance(box, dict) else enumerate(box):
            if isinstance(value, (dict, list)):
                box[key] = value.copy()
                if value:
                    stack.append(box[key])
    return root


def _needs_private_read(run_dir):
    # A plain read has more frames for deeply nested JSON. Skip missing files and known non-records.
    path = os.path.join(run_dir, "run.json")
    stamp = parsed._restat(path)
    kept = parsed.kept(path, run_record._state) if stamp is not None else None
    return stamp is not None and (kept is None or kept[0] != stamp)


def after_merge_checks(state, dry_run, log, now=None):
    """Follow live health, and hand one break per repository back to fix.

    The oldest failing merge after the newest passing merge is handed back, once.
    A newer unreadable health waits a tick. A break found is kept until a
    seat at its prompt is told it, however long past the window, with its composer mark,
    as a finished run's is, so a line whose Enter did not land is entered by the next tick
    instead of typed twice; a break already told stays told when its commit slides out of
    the window, until a later green commit -- or quiet with no red left -- ends it.
    """
    started = time.time()
    now = started if now is None else now
    episodes = state.setdefault("after_merge", {})
    if not isinstance(episodes, dict):
        episodes = state["after_merge"] = {}
    if not dry_run:
        release_history.prune(state, now)   # saved by this tick's state save, if by nothing sooner

    def _save(write=save_state):
        try:
            write(state)
            return True
        except (config.Error, OSError, ValueError, AttributeError, KeyError,
                TypeError) as exc:
            log(f"WARN could not record the after-merge mark: {exc}")
            return False

    def _when(value):
        return value if run_record.finite_number(value) else None

    def _at():
        # the tick's time advanced by its own elapsed time, which a clock set back cannot undo
        return now + max(0, time.time() - started)

    directories = run_record.run_dirs()
    grouped = {}
    notified, expired, expired_claimed = set(), {}, set()
    probes = {"clock": (started, now)}  # retain an injected tick time while its probes advance
    # Every run's, one read for every merged run's question about its seat (`handback.rides`):
    # one read each was 5167 files read 200 times a tick (30 Oct 2026).
    records = []
    with run_record.share_strings():
        for run_dir in directories:
            st = run_record.read_state(run_dir, shared=True)
            if st is None and _needs_private_read(run_dir):
                st = run_record.read_state(run_dir)
            st = st or {}
            undone = isinstance(st.get("undone"), dict)
            if st.get("merged") or undone:
                st = _detach_record(st)
            records.append((run_dir, st))
            if undone:
                try:
                    _tell_undone(run_dir, st, dry_run, log, now)
                except PASS_ERRORS as exc:
                    log(f"WARN run {run_dir.name}'s revert notice could not be delivered: {exc}")
            if not st:
                continue
            run_id = st.get("run_id")
            claim = history.run_key(run_id or run_dir.name) if run_id != run_dir.name else None
            if claim and claim != run_dir.name:
                expired_claimed.add(claim)
            if not st.get("merged"):
                continue
            finished = _when(st.get("finished_at"))
            if finished is None or not 0 <= now - finished:
                continue
            # Past the window, retain failed probes and passes that bound their episodes.
            # A declaration no probe ever ran is let go, the merge commit unasked.
            inside = after_merge_window(st, now)
            if (not inside and "output" not in (st.get("health") or {})
                    and not st.get("live_at") and not st.get("deployed")):
                continue
            pr_url = st.get("pr")
            if not isinstance(pr_url, str) or not pr_url:
                continue
            parsed = after_merge_repo(pr_url)
            if not parsed:
                continue
            with suppress(KeyError, OSError, TypeError, ValueError):
                _merge_origin(run_dir, st, probes)
            key = parsed[3]
            grouped.setdefault(key, []).append(
                (finished, run_dir.name, run_dir, st, pr_url))
            if run_id == run_dir.name and not dry_run and st.get("live_notified"):
                live_at = st.get("live_at")
                if inside:
                    if (not st.get("deployed") and "health" not in st
                            and st.get("merge_sha") and live_at and run_record.finite_number(live_at)):
                        notified.add(run_dir.name)
                elif (st.get("merged") is True and st.get("state") == "pass"
                      and ((health := st.get("health")) is None
                           or isinstance(health, dict) and "output" not in health)
                      and ("started_at" not in st
                           or run_record.finite_number(st["started_at"]) and st["started_at"] <= finished)
                      and live_at and run_record.finite_number(live_at) and finished <= live_at <= now):
                    expired[run_dir.name] = (history.run_repo(st), finished, st.get("merge_sha"), live_at)
    # A pass with nothing left to monitor may still owe history a lost or skewed write.
    # One exact snapshot spares settled runs two history writes and a delivery lock each tick.
    proven, _ = history.run_evidence(notified, now=now, exact_live=True)
    if expired:
        candidates = ({name: receipt for name, receipt in expired.items() if name not in expired_claimed}
                      if expired_claimed else expired)
        history.restore_live_at(candidates, now=now, log=log)
    projects = {}
    for key in sorted(set(grouped) | set(episodes)):
        found = sorted(grouped.get(key, []))
        statuses = projects[key] = []
        expired_health = []

        def close_health():
            # Once the episode owns the evidence, an expired probe no longer needs polling.
            if not dry_run:
                for directory, seen in expired_health:
                    def close(current):
                        # Without this failure, its earlier live_at would end the episode as a pass;
                        # a probe recorded since it was read is a replacement nobody has heard.
                        if not current.get("live_at") and current.get("health") == seen.get("health"):
                            current.pop("health", None)

                    try:
                        _record_merge(directory, seen, close)
                    except FileNotFoundError:
                        continue    # archived meanwhile: no probe polls it, and other repositories wait

        for finished, name, run_dir, st, pr_url in found:
            settled = proven.get(name) == (st.get("merge_sha"), st.get("live_at"))
            if ((settled or not after_merge_window(st, now)) and st.get("live_at")
                    and st.get("live_notified") and "output" not in (st.get("health") or {})):
                # A recorded pass remains a cutoff without rediscovering its commit or health.
                statuses.append((finished, name, run_dir, st, st.get("merge_sha"), pr_url,
                                 "passed", None, None))
                continue
            verdict = []
            sha = _lookup_merge(run_dir, st, log, probes, verdict)
            if sha is None:
                statuses.append((finished, name, run_dir, st, None, pr_url,
                                 verdict[0] if verdict else "unknown", None, None))
                continue
            try:
                health = after_merge_health(run_dir, st, key, sha, pr_url, now,
                                            dry_run, log, probes, records)
            except (config.Error, OSError, ValueError, AttributeError, KeyError, TypeError) as exc:
                health = ("unknown", None, None) if st.get("health") or st.get("live_at") else None
                if health:
                    log(f"WARN run {name}'s health could not be followed: {exc}")
            if not after_merge_window(st, now) and health and health[0] == "failed":
                expired_health.append((run_dir, dict(st)))
            verdict, check, url = health or ("ignored", None, None)
            statuses.append((finished, name, run_dir, st, sha, pr_url, verdict, check, url))
        try:
            reverting = after_merge_revert(statuses, probes, key, now + (time.time() - started), dry_run, log)
        except PASS_ERRORS as exc:
            log(f"WARN {key}'s release could not be reverted: {exc}")
            reverting = None
        episode = episodes.get(key)
        if isinstance(episode, str):
            episode = episodes[key] = {"notified": episode} if episode else {}
        elif not isinstance(episode, dict):
            if episode is not None:
                episodes.pop(key, None)
            episode = {}
        if (reverting and reverting[0][1] not in
                (episode.get("run"), (episode.get("pending") or {}).get("run"))
                and not (episode.get("pending") or {}).get("typed")):
            # A live release's revert supersedes an older break, once any typed line is sent.
            episodes.pop(key, None)
            episode = {}
        notified = episode.get("notified")
        if not isinstance(notified, str) or not notified:
            notified = None
        if notified:
            ended = _when(episode.get("finished"))
            if ended is None:
                ended = _when(episode.get("at"))
            shas = [entry[4] for entry in statuses]
            if notified in shas:
                at = max(i for i, sha in enumerate(shas) if sha == notified)
                # Its own re-run going green ends it too, so a later break gets told.
                if any(entry[6] == "passed" for entry in statuses[at:]):
                    episodes.pop(key, None)
                    notified = None
                else:
                    close_health()
                    continue
            elif ended is None:
                episodes.pop(key, None)
                notified = None
            elif any(entry[6] == "passed" and entry[0] > ended for entry in statuses):
                episodes.pop(key, None)
                notified = None
            elif not any(entry[6] in ("failed", "pending", "unknown")
                         for entry in statuses):
                episodes.pop(key, None)
                notified = None
            else:
                close_health()
                continue
            if notified:
                continue
            episode = {}
        pending = episode.get("pending") if isinstance(episode.get("pending"), dict) else None
        if pending:
            line = pending.get("line")
            sha = pending.get("sha")
            finished = _when(pending.get("finished"))
            run_name = pending.get("run")
            if (pending.get("source") != "health" or not isinstance(line, str) or not line
                    or not isinstance(sha, str) or not sha or finished is None
                    or not isinstance(run_name, str) or not run_name):
                mark = pending.get("typed")
                if not dry_run and isinstance(mark, dict) and mark.get("line"):
                    # Finish text already typed before discarding the receipt that owns it.
                    seat = next((s for s in orch.sessions() if after_merge_live(s)
                                 and s.get("created") == mark.get("seat")), None)
                    if seat and not type_at_prompt(seat, mark["line"], log, typed=mark):
                        continue
                episode.pop("pending", None)
                if not episode and episodes.get(key) is episode:
                    episodes.pop(key, None)
                pending = None
            # As a told break: its own re-run going green ends it too.
            elif any(entry[6] == "passed" and (entry[0] > finished or entry[4] == sha)
                     for entry in statuses):
                episodes.pop(key, None)
                log(f"run {run_name}'s after-merge notice is over: {key} went green")
                pending = None
        if not pending:
            candidate, at = (reverting[0], statuses.index(reverting[0])) if reverting else (None, -1)
            for i, entry in enumerate([] if reverting else statuses):
                if entry[6] == "passed":
                    candidate, at = None, -1
                elif entry[6] == "failed" and candidate is None:
                    candidate, at = entry, i
            if candidate is None:
                close_health()
                continue
            if not reverting and any(entry[6] == "unknown" for entry in statuses[at + 1:]):
                log(f"WARN {key}: a newer merge's health is unreadable; "
                    "the after-merge notice waits a tick")
                continue
            finished, run_name, run_dir, st, sha, pr_url, _, check, url = candidate
            target = after_merge_target(st)
            line = reverting[1] if reverting else after_merge_line(check or "A check", target, url or pr_url)
            try:
                session = transitions.launched_session(st)
            except config.Error:
                session = None
            pending = {"sha": sha, "line": line, "typed": None, "run": run_name,
                       "check": check, "source": "health", "finished": finished,
                       "target": target, "session": session}
            if not dry_run:
                # Kept until it is told or its repository goes green: a seat in a turn is
                # told at its next prompt, past the window its merge leaves meanwhile
                episodes[key] = {"pending": pending}
                release_history.accept(state, pending, run_record.read_state(run_dir), _at())
                if not _save():
                    continue  # The run's failed probe is still the only durable evidence.
        check = pending.get("check")
        target = pending.get("target") or "main"
        if dry_run:
            log(f"would hand run {run_name} back for {check} on {target}: {line}")
            continue

        def kept(mark, pending=pending):
            pending["typed"] = mark
            _save(_save_state_locked)

        session = pending.get("session")
        # The receipt runs under the seat lock. Take state_lock first, as orch.rename does.
        with state_lock():
            told = after_merge_deliver(config.RUNS / run_name,
                                       {"launched_session": session} if session else {}, key, line,
                                       log, typed=pending.get("typed"), receipt=kept)
        if told:
            episodes[key] = {"notified": sha, "at": now, "run": run_name, "check": check,
                             "finished": finished}
            release_history.handed_back(state, pending, _at())
            _save()
            broke_after_merge(run_name, log)
            log(f"handed run {run_name} back for {check} on {target} after its merge")
        elif pending.get("typed"):
            log(f"run {run_name}'s after-merge notice sits in a composer; "
                "the next tick presses Enter")
        else:
            log(f"run {run_name}'s after-merge notice waits for a live seat at its prompt")
        close_health()
    if not dry_run:
        discover_deployments(projects, probes, now + (time.time() - started), log)


def runs_health(runs, now):
    """The runs started in the last day: how many ended, how many are going, and each lost by
    name -- a dead loop (`dead_loop`) the tick's pass has had a tick to resume; then the endings
    owed, however old; and whether any is lost."""
    try:
        tick = load_state()["tick"]
        took = tick["ended_at"] - tick["started_at"]
    except (KeyError, TypeError):
        took = 0
    grace = max(config.WATCH_INTERVAL, 2 * took)
    started = ended = 0
    owed, lost = [], []
    for run_dir, state in runs:
        finished = state.get("finished_at")
        dated = run_record.finite_number(finished)
        if handback.owes_ending(state):
            owed.append(now - (finished if dated else run_last_write(run_dir)))
        begun = state.get("started_at")
        if not run_record.finite_number(begun) or now - begun >= 86400:
            continue
        started += 1
        if state.get("state") in run_record.ENDED:
            ended += 1
        else:
            try:
                # Unreadable ownership on a live PID raises in `process_active` so destructive
                # callers (stop, reap) neither kill an unverified PID nor interrupt a live run.
                dead = dead_loop(state, run_dir, now)
            except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
                dead = None
            if dead and (age := now - run_last_write(run_dir)) >= grace:
                lost.append(f"{run_dir.name} ({terminal_mod.format_age(age)} since last write)")
    pending = f"{len(owed)} ending{'s' if len(owed) != 1 else ''} owed"
    if owed:
        pending += f", oldest {terminal_mod.format_age(max(owed))}"
    line = (f"{started} started in the last day · {ended} ended · "
            f"{started - ended - len(lost)} going · {pending}")
    if lost:
        line += f" · lost: {', '.join(lost)}"
    return line, bool(lost)


def gates_health(runs):
    """Gate use from the ledger, with live waits taking precedence over their last poll."""
    from . import gate
    now, holding = time.time(), set()
    last = history.gate_holds()
    behind = gate.slot_queue()[2][1:]
    for _, state in runs:
        try:
            if not run_record.process_active(state):
                continue
        except (TypeError, ValueError, AttributeError, OSError):
            continue
        if state.get("state") == "queued" and state.get("slot_waiting"):
            kind = "count" if state.get("run_id") in behind else state.get("slot_wait_kind")
            if isinstance(kind, str) and (name := history.SLOT_GATES.get(kind)):
                holding.add(name)
        if gate.gate_turn_note(state):
            holding.add("suite turns")
    # A line's checker marks no run record. Its locked wait file lives only while it waits.
    for path in run_record.runs_entries(".landing-wait-"):
        try:
            with path.open() as file:
                fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            holding.add("suite turns")
        except OSError:
            pass
    parts = []
    for name in ("admission", "suite turns", "memory"):
        at = last.get(name)
        if name in holding:
            status = "holding now"
        elif at is None:
            status = "never held"
        else:
            days = max(0, int((now - at) // 86400))
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(at))
            status = f"{days} day{'s' if days != 1 else ''} idle, last held {when}"
        parts.append(f"{name} {status}")
    return " · ".join(parts)


def doctor(argv):
    """`ak doctor`: where the agents run, whether the tick that watches them is alive, what each
    machine ak may use is, and any model set to an effort its model does not take, its `effort`
    or the one a role runs it at.

    The first lines are read and never asked, so they cost nothing on a host already in
    trouble -- which is the host this is typed on -- and come out before the efforts, which
    ask each harness for its models.  A model the owner set to an effort it does not take is
    named here and left as it is: the owner chose it, and the `c` screen is where it changes.
    Exits 1 when the tick reads as hung or a run started in the last day is lost, after everything
    else has been said. Endings owed to a busy seat are shown, however old, and never fail it.
    """
    if command_help.show("doctor", argv):
        return 0
    if argv:
        raise config.Error(f"usage: ak doctor  (got {argv[0]!r})")
    print(orch.slice_line())
    tick, hung = tick_health()
    print(f"tick  {tick}", flush=True)
    from . import closed_runs
    cfg = config.load()
    # A harness takes up to eight seconds to list its models. Asked here, they answer side by
    # side while the runs are read; one after another, below, they held up every new version of
    # ak for 20 s (28 Dec 2026).
    for harness in {entry.get("harness") for entry in map(cfg["models"].get, config.offered(cfg))
                    if config.model_id(entry)}:
        config.catalog_now(harness, cfg)
    now = time.time()
    receipts = {}
    recent, remember = closed_runs.pending(now - 86400, receipts)
    runs, stuck = runs_health(recent, now)
    print(f"runs  {runs}", flush=True)
    print(f"gates  {gates_health(recent)}", flush=True)
    from . import night_review
    print(night_review.doctor_line(receipts), flush=True)
    from . import machines
    print("\n".join(f"machine  {machine}" for machine in machines.known(cfg)), flush=True)
    wrong, catalogs = [], {}

    def listing(harness):
        # One lookup per harness in a diagnostic: a slow listing finishing mid-loop must neither
        # wait again per model nor split identical entries across old and new answers.
        if harness not in catalogs:
            catalogs[harness] = config.catalog(harness, cfg)
        return catalogs[harness]

    for name in config.offered(cfg):
        entry = cfg["models"][name]
        takes = config.efforts(entry.get("harness"), config.model_id(entry), listing)
        for key in config.ROLE_EFFORTS.values():
            if (key == "effort" or key in entry) and entry.get(key) not in takes:
                wrong.append(f"{key}  {name}: {entry.get('model')} takes {' '.join(takes)}, "
                             f"not {entry.get(key)}")
    print("\n".join(wrong) or "effort  every model takes the effort it is set to", flush=True)
    remember()
    return 1 if hung or stuck else 0


# What a pass of the tick may raise and leave the rest of the tick to run: the pass says so in
# one WARN line, and the next pass starts as if nothing had happened.
PASS_ERRORS = (config.Error, OSError, TypeError, ValueError, AttributeError, KeyError)


def offer_endings(log):
    """Detect lost loops even when no phone opens the menu and GitHub is unavailable.

    A seat takes one line at each quiet prompt, so the endings that wait on its decision go
    before those of runs that merged, which only tell it so: a failed run's ending waited
    behind six merged runs' (6 Oct).  A seat found off its prompt is read once a pass: its
    other endings are marked waiting for the next pass instead of reading the same screen
    again each.
    """
    ended, records = [], []     # `records`: this pass's census, each seat's question answered from it
    for run_dir in run_record.run_dirs():
        try:
            # The retry passes have read this archive. Only a reap needs a private copy.
            saved = run_record.read_state(run_dir, shared=True)
            if not saved:
                continue
            if handback.settled_ending(saved):
                records.append((run_dir, saved))
                continue
            receipt = run_record.read_state(run_dir)
            if receipt:
                receipt = handback.reap(run_dir, receipt)
                records.append((run_dir, receipt))
                if receipt.get("state") in run_record.ENDED:
                    ended.append((run_dir, receipt))
        except PASS_ERRORS as exc:
            log(f"WARN cannot check run {run_dir.name}: {exc}")
    busy = {}   # seats this pass found not taking a line, and what it read (`handback.hand_back`)
    for run_dir, receipt in sorted(ended, key=lambda found: bool(found[1].get("merged"))):
        try:
            # Every ending nobody has heard is offered again here, not only one a flag was left
            # on: a hand-back the run could not type goes in at the next quiet prompt, and so
            # does the ending of an attempt that was reaped without one.  `announce` decides
            # again which path it is, so a seat that died since is reopened to hear it.
            if handback.owes_ending(receipt):
                handback.announce(receipt, run_dir, log, busy=busy, records=records)
            # A question the seat never took is typed again before the user hears it; one it
            # took whose ping failed is only pinged, and so is one kept before `asked` was,
            # whose typing nobody knows the end of.
            question = receipt.get("pending_inbox")
            if question and ask_inbox(
                    config.load(), question["question"], question["url"],
                    question["sha"], log, asked=question.get("asked", True),
                    typed=lambda: handback.mark_delivery(
                        run_dir, receipt, pending_inbox={**question, "asked": True})
                    ) == 0:
                # struck off the record as it stands, never off this copy of it: the run's own
                # loop can have handed the ending back while the question was going out, and a
                # whole save from here would put that back to undelivered and say it twice
                handback.mark_delivery(run_dir, receipt, pending_inbox=None)
        except PASS_ERRORS as exc:
            log(f"WARN cannot check run {run_dir.name}: {exc}")


def keep_conversations():
    """Give each conversation of every seat, those it left included (`notify.conversations_of`),
    ak's own name for its file where its harness keeps one (`Harness.keep`).  A harness deletes
    such a file weeks after its last write, and with it the owner's words the done check reads;
    a tick every few minutes names it many times over before then."""
    for name in config.session_records():
        for plugin, record, cwd, conversation in notify.conversations_of(name):
            plugin.keep(record, cwd, conversation)


def local_passes(state, dry_run, log):
    """The tick's passes that owe GitHub nothing, in the order they run.

    Each is (its name, the pass, whether a dry run runs it too).  A name is one to three
    lowercase words, no other pass's, and all a pass is known by: `main` builds the WARN line
    of one that raises from it, and the line of one that takes over a second.
    A dry run runs only the passes it can tell `dry_run`, and reads usage off the cache as it
    stands: reading that file probes nothing, and a dry run changes nothing.

    Each pass re-derives placement or state from what it finds: a finding remembered from one
    tick to the next loses its race.
    """
    from . import (alive, cores, gc, history, job as jobs, kept_count, logins, machine_setup,
                   machines, night_review, nightly, retire, run, verification_service, waiter, warm)
    providers, fetched = {}, set()

    def fetch_rules():
        published = []
        try:
            orch.fetch_projects(fetched, published)
        finally:
            if published:
                verification_service.tick(published)

    def read_usage():
        # Of the snapshot, not of the adapters: a provider is asked at most once per
        # usage.PROBE_EVERY, a minute, so with no menu open this tick is what keeps the
        # readings current. Muse's adapter keeps its paid probe on its own longer interval,
        # and this read never spends a reset. The read itself is handed on, never a copy:
        # a `usage.Readings` is what tells `readiness` to check each harness can run.
        nonlocal providers
        providers = (staffing._cached_providers() if dry_run
                     else usage.collect(config.load(), refresh=True))

    return (
        # Merge checks can wait on a history writer throttled by the runs' old MemoryHigh.
        ("seat headroom", lambda: run.give_way(state, log), False),
        # A merged change's `health:` needs no GitHub, and the seats' passes below read its
        # `live_at` this tick (`awaiting_live`).  The pass's own gh calls fail on their own,
        # and the next tick asks again.
        ("merge checks", lambda: after_merge_checks(state, dry_run, log), True),
        # Up before the seats a reboot closed are back, though no menu was opened since: each event
        # of theirs would else be looked at by a Python of its own, which reads every run.
        ("warm looker", lambda: config.session_records() and warm.start("look"), False),
        ("boot resume", lambda: resume_after_boot(config.load(), dry_run=dry_run, log=log), True),
        # The owner, 9 Nov 2026, removed seat sleeping: a seat stays open until the owner closes
        # it, whatever its rest and whatever memory reads.  One an older ak put to sleep comes
        # back here, as after a reboot; what is owed it meanwhile waits for it (`slept`).
        ("slept seats", lambda: reopen_slept(config.load(), log), False),
        ("held lines", lambda: finish_own_lines(config.load(), log), False),
        ("draft return", lambda: drafts_back(config.load()), False),
        ("rebooted turns", lambda: continue_turns(config.load(), log), False),
        # A run parked on an expired login is resumed, silently, the moment that harness's
        # `auth` verb passes again: before the seats, so no seat reads a login back as one to fix.
        ("login resume", lambda: resume_waiting_login(dry_run=dry_run, log=log), True),
        # the seats early, and never behind the `gh api user` gate: a stalled seat is the one
        # thing on this tick that nothing else will ever get to, and a gh that is down is no
        # reason to leave it stuck
        ("seat health", lambda: health(config.load(), state, dry_run, log), True),
        ("switched turns", lambda: continue_turns(config.load(), log, accounts=True), False),
        # A dead loop is resumed before the stall ladder and before reap, so the same tick
        # continues it and reap does not turn it into an interruption ...
        ("dead loops", lambda: resume_dead_loops(config.load(), dry_run, log), True),
        # ... and a job whose launcher died is relaunched, so its waiting tasks start too.
        ("dead jobs", lambda: resume_dead_jobs(dry_run, log), True),
        # Silent runs are recovered from outside the loop, whatever it is doing: nothing new
        # has to be started.
        ("stall recovery", lambda: recover_runs(config.load(), dry_run, log), True),
        # A seat whose own shell holds a core is owed a line saying so, before "owed lines".
        ("seat cores", lambda: cores.tell(state, log), False),
        ("state save", lambda: save_state(state), False),
        ("usage refresh", read_usage, True),
        # ... and each seat waiting for usage settled again on what it read.  The refresh stays
        # after seat health: an adapter may take 30 s to answer, and no seat's look waits on it.
        ("usage waits", lambda: usage_waits(config.load(), state, log), False),
        # when each subscription's login ends and whose it is, each asked hourly at most; one
        # ending within 3 days pages the owner once a day, and so does a worker token
        ("login reminder", lambda: logins.remind(config.load()), False),
        ("token reminder", lambda: remind_worker_tokens(state.get("worker_tokens")), False),
        # The owner is paged of each machine whose copy of this home is an hour old: one that
        # stopped, off or its job lost, pages nobody itself.
        ("standby copies", standby.tell, False),
        # An exhausted run waits for a provider window and resumes itself when one refills, on
        # the usage just read; a run in error, on the loop's transient ladder, hourly at most;
        # one waiting on a rebase conflict, after the next merge to main. All silently, never
        # waiting on the run.
        ("exhausted resume",
         lambda: resume_exhausted(config.load(), providers, dry_run=dry_run, log=log), True),
        ("error retry", lambda: resume_errored(dry_run=dry_run, log=log), True),
        ("waiting resume", lambda: resume_waiting(dry_run=dry_run, log=log), True),
        # History is never replayed: endings older than an hour are marked here, in one line
        # with the count, before any of them is offered again.
        ("old endings", lambda: sweep_preexisting(log), False),
        ("endings", lambda: offer_endings(log), False),
        # A job that finished while its seat was mid-turn hands its line back at the next quiet
        # prompt, the way one of its runs does; a seat whose `ak wait` names a pull request or
        # run that is over is told so, which ends the wait; a seat ak reopened, what it missed.
        ("job handbacks", lambda: jobs.deliver_job_handbacks(log), False),
        ("ended waits", lambda: wait_over(config.load(), log), False),
        ("owed lines", lambda: [tell_moves(name, log) for name in config.session_records()], False),
        # Every feature switch on for everyone for two weeks becomes a line in the plan of a seat
        # on its project, to take out of the code.
        ("switch retirement", lambda: retire.hand(log), False),
        ("seat tokens", lambda: seat_tokens.read(0, 0), False),
        ("conversation names", keep_conversations, False),
        ("history sync", lambda: transitions.history_agree(log), False),
        # The tick alone moves history's WAL into the database, holding no lock of ak's but its
        # own, so no writer holds the others through those syncs (`waiter.connect`).
        ("history checkpoint", lambda: waiter.checkpoint(history.path()), False),
        # The first tick of a week writes the board with its largest loss, and the `audit`
        # seat, opened with `[audit]`'s models, is told it at its quiet prompt.
        ("weekly audit", lambda: tell_audit(config.load(), log), False),
        # What the owner typed into a seat's turn after it asked answers its question before
        # the cards are read, so no card goes out for a question they answered.
        ("typed answers", lambda: notify.answer_typed(log=log), False),
        # Cards are derived from every session's current three-state word, including seats
        # whose panes were not available to the health pass.
        ("card transitions", lambda: notify.tick_cards(log=log), False),
        # Late cards after it: a question that ended since the last tick has its card retired
        # by then (`notify._retire`), so none goes out late for it.
        ("notification retry", lambda: notify.retry_pending(dry_run=dry_run, log=log), True),
        # A seat whose harness ends without ak ending it comes back at once (`orch.cmd_ended`),
        # on a server started before its conf said so too ...
        ("server hooks", orch.set_hook_options, False),
        # ... and one that died under its running runs, after its endings were announced to it.
        ("seat revival", lambda: revive_seats(config.load(), log), False),
        # A client's hook that was lost, or a weight systemd reset, heals here.
        ("seat weights", front.once, False),
        ("seat order", seat_switch.keep, False),
        # Expensive collection runs detached; malformed retention metadata cannot stop a tick.
        ("collection", lambda: gc.schedule_gc(log), False),
        ("kept count", lambda: kept_count.schedule(log), False),
        ("exit clocks", orch.stamp, False),
        ("seat sweep", lambda: orch.sweep(log), False),
        ("ended logins", lambda: gc.stop_ended_logins(log), False),
        ("leftover sweep", lambda: owner.sweep(log), False),
        # The shared browser's idle tabs are reaped: a machine with no browser on CDP costs one
        # refused connection and nothing else.
        ("browser tidy", lambda: browser.tidy(log), False),
        # Each machine ak may use is asked what it is; one that does not answer holds the tick no
        # longer than its ssh timeout.
        ("machine check", machines.check, False),
        # A merge to a project reaches its seats' rulebooks: their next prompts name it.
        ("project rules", fetch_rules, False),
        # ... and what each needs of this machine, made ready in the background: once here for
        # each version of its `setup:`, and again after a try that failed
        ("project setups", machine_setup.tick, False),
        # ... and whether each seat's product is up, read from this machine, not the product's
        ("alive checks", lambda: alive.tick(fetched), False),
        # ... and whether a project's night failed, which its own host read: a fix run, unasked
        ("night reads", lambda: nightly.tick(log), False),
        ("night review", lambda: night_review.tick(log), False),
        # Catch merges made elsewhere and missed starts late in the tick, so little of
        # this tick's old code is left to run over new files.
        ("live update", lambda: update.go_live(log), False),
        # ... and then every harness: a newer release is upgraded by a child started on that
        # new code, gated and put back where a gate fails, and no tick waits on it.
        ("harness upgrade", lambda: update.keep_current(log), False),
    )


@contextmanager
def _tick_tries():
    global _TICK_TRIED
    previous, _TICK_TRIED = _TICK_TRIED, set()
    try: yield
    finally: _TICK_TRIED = previous


@contextmanager
def _follow_asking(held, followed):
    try:
        yield
    finally:
        # The owner, 19 Nov 2026: "Obvisouly the account should switch if another has usage
        # remaining. This should happen as fast as possible."; asked on 28 Nov 2026 whether to
        # drop the switch at a dialog put away: "Restructure and build".  Once the lock is given
        # back (even when an error unwinds it), an asking made past our last take gets one tick,
        # marked so it starts no chain; one made after the release takes the lock itself.
        if held is not None and not followed and seat_pass.standing():
            start_tick(follow=True)


def main(argv):
    if argv == ["--go-live"]:
        stamp_log()
        update.go_live(tick_log)
        return 0
    if argv[:1] == ["--live"]:
        if len(argv) != 2 or Path(argv[1]).name != argv[1] or argv[1] in (".", ".."):
            raise config.Error("usage: ak watch --live RUN")
        return live_follower(argv[1])
    if command_help.show("watch", argv):
        return 0
    dry_run = argv == ["--dry-run"]
    if argv and not dry_run:
        raise config.Error(f"usage: ak watch [--dry-run]  (got {argv[0]!r})")
    # every line of a real tick, the overlap line included, bounds the log on its way out; a
    # dry run renames nothing at all, and the log it may be printing into is no exception
    log = print if dry_run else tick_log
    if not dry_run:
        stamp_log()
    # A client's home may be a copy of its server's, at the same paths: a tick here would resume,
    # land and tell all of it a second time, so it reads and writes nothing, not even the lock
    # or the config's old names, which bin/ak renames for every other command.  Its line is
    # printed, not `tick_log`'s: a roll of the log takes a lock in the state folder.
    alias = config.server_alias()
    if alias:
        from . import machines
        print(f"this machine is a client of {machines.label(alias)} and runs no tick")
        return 0
    config.migrate_policy()
    if dry_run:
        log(tick_health()[0])
        held = None
    else:
        config.ensure_dirs()
        # A home that owes a proof it has not got (`pause.owes_proof`) puts the lease on ak's
        # remote where it holds none, before the lock: a tick that runs long holds that, and the
        # lease must be written while it does.  Whatever ends the turn, the next firing's turn
        # reads what the remote holds.  So does one keeping a value it made, whatever its records
        # say: `pause` holds it to its proof, which only its turns keep young.  None while a
        # machine it gives home back to says it is steady: it stands still, and that machine's
        # watch takes the lease.  One back from a restart whose proof is already `pause.STALE`
        # old reads its swap back, so this firing need not stand still till the next one's read.
        if (pause.owes_proof() or lease.proof_age() is not None) and not hand_back.due():
            with suppress(Exception):
                lease._turn(confirm_after=pause.STALE)
        # ... and one that has not known for long that it is the home stands still, none of the
        # tick's work done, and becomes the client of a machine that says it is home.  One keeping
        # no value watches the lease it read as a standby does, and removes it once it has stood
        # still `lease.STILL`, as the machine holding it may have stopped for good: the next
        # firing's turn creates the lease as a home does.  One with a proof holds the lease or is
        # giving it back, and watches nothing.
        if pause.paused():
            if lease.proof_age() is None:
                lease.watch(True, lease.removal)
            step_down.where_another_is_home()
            return 0
        try:
            previous = tick_lock_path().stat().st_mtime   # before the lock stamps our start
        except OSError:
            previous = None
        held = tick_lock()
        if held is None:
            pid, started = tick_holder()
            holding = max(0.0, time.time() - started)
            minutes = int(holding // 60)
            # before any line or page, whose own locks a throttled process may hold
            try:
                from . import run
                run.ease_memory(load_state, log)
            except Exception as exc:    # whatever it was, this firing still ends as a skipped tick
                log(f"WARN seat headroom did not run: {exc}")
            log(f"tick already running (pid {pid}, for {minutes} min)")
            if holding >= TICK_HUNG:
                log(f"WARN the tick holding the lock has been running for {minutes} min; "
                    "look at it, and kill it if it is hung")
            # An hour is the page floor: a 36-minute tick has ended unaided here.
            if holding >= 2 * TICK_HUNG:
                tick_notice(since=started,
                            line=f"🔴 ak ticks stopped ending · pid {pid} has held the lock "
                                 f"for {minutes} min", log=log)
            return 0
    followed = held is not None and bool(os.environ.pop(TICK_FOLLOW_ENV, ""))
    # one reading of the process table for the whole tick: every seat it looks at is told
    # from a watcher loop by the same `ps`
    with _follow_asking(held, followed), held if held is not None else nullcontext(), orch.one_reading(), _tick_tries():
        state, began, slowest = load_state(), time.time(), (0.0, "")

        def timed(name, step):
            # monotonic, so a clock set mid-pass never shows as the pass's time
            nonlocal slowest
            start = time.monotonic()
            try:
                return step()
            finally:
                took = time.monotonic() - start
                if took > 1 and not dry_run:
                    log(f"{name} took {took:.1f} s")
                slowest = max(slowest, (took, name))

        def asked(stage=3):
            # The owner, 19 Nov 2026: "Obvisouly the account should switch if another has usage
            # remaining. This should happen as fast as possible."; asked on 28 Nov 2026 whether
            # to drop the switch at a dialog put away: "Restructure and build".  The tick stays
            # the only process that passes over a seat, and passes over any seat asked for
            # between its other passes instead of waiting for the next tick.
            if dry_run or not (names := seat_pass.take()):
                return
            passes = (("rebooted turns", lambda: continue_turns(config.load(), log, names=names)),
                      ("seat health", lambda: health(config.load(), state, False, log, names)),
                      ("switched turns", lambda: continue_turns(config.load(), log, accounts=True, names=names)))
            for step_name, step in passes[:stage]:
                try:
                    timed(step_name, step)
                except PASS_ERRORS as exc:
                    log(f"WARN {step_name} did not run: {exc}")

        crashed = False
        try:
            if not dry_run:
                tick = state.get("tick")
                last = generation(tick.get("ended_at")) if isinstance(tick, dict) else 0
                # The doctor's end records an exit even on an exception. Paging needs a
                # clock only a tick without an uncaught failure can advance.
                since = generation(state.setdefault("tick_completed_at", last or began))
                # A recent start distinguishes repeated failures from a host or cron gap.
                if (since and began - since >= 2 * TICK_HUNG and previous is not None
                        and began - previous < TICK_HUNG):
                    tick_notice(since=since, line="🔴 ak ticks stopped ending · no tick has "
                                f"ended for {int((began - since) // 60)} min", log=log)
            stage = 0
            for name, step, also_dry in local_passes(state, dry_run, log):
                if also_dry or not dry_run:
                    if stage or name in ("rebooted turns", "seat health"):
                        asked(stage)
                    try:
                        timed(name, step)
                    except PASS_ERRORS as exc:
                        log(f"WARN {name} did not run: {exc}")
                    stage = max(stage, {"rebooted turns": 1, "seat health": 2,
                                        "switched turns": 3}.get(name, 0))
            asked()
            user, why = timed("github user", lambda: gh_json(config.RUNS, "api", "user"))
            me = user.get("login") if isinstance(user, dict) else None
            if not isinstance(me, str) or not me:
                # No GitHub is no reason to lose a tick: everything above has already run, and
                # only the GitHub passes are skipped.  gh's advice runs to several lines; one
                # line is the whole point here.
                reason = " ".join((why or "gh api user failed").split())[:160]
                if not LOGGED_OUT.search(reason):
                    # A timeout or an outage is not a login to go and fix, and saying it is
                    # would put a red word on seats whose credentials are perfectly good.  An
                    # expiry an earlier tick did see stands until a tick can ask again and be
                    # answered.
                    log(f"WARN GitHub is unavailable; PR checks skipped ({reason})")
                    return 0
                # This one is the user's to fix, and is written down for every seat to say so.
                log(f"gh is not logged in; PR checks skipped ({reason})")
                state["gh_out"] = {"at": time.time()}
                return 0
            state.pop("gh_out", None)
            asked()
            timed("incoming prs", lambda: incoming(state, me, dry_run, log))
            asked()
            timed("outgoing prs", lambda: outgoing(state, me, dry_run, log))
            return 0
        except BaseException:
            crashed = True
            raise
        finally:
            # However the tick ends, the next one and `ak doctor` find when it ran and what
            # held it up most; a dry run writes nothing.
            if not dry_run:
                took, name = slowest
                state["tick"] = {"started_at": began, "ended_at": time.time(),
                                 "slowest": {"pass": name, "seconds": round(took, 1)}}
                if not crashed:
                    state["tick_completed_at"] = state["tick"]["ended_at"]
                try:
                    save_state(state)
                except BaseException:
                    crashed = True      # the next tick finds no completion: nor does the move
                    raise
                finally:
                    versions.final(state["tick"]["ended_at"], completed=not crashed)
                if not crashed:
                    tick_notice(ended=state["tick"]["ended_at"], log=log)
