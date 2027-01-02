"""One headless model call: role preamble + task text -> adapter -> final.md."""

import io
import json
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import nullcontext, suppress
from pathlib import Path
from types import FunctionType

# `ak hand-in` imports this module for RUN_MARKER alone: what only a command or turn needs loads there
from . import box, command_help, config, hand_in, host, record

# Each role's rules hold only what a worker cannot learn as it acts: a rule ak enforces with a
# refusal that names the fix teaches itself when it bites, and has no line.  A judgement says
# why no check holds it, which names the check to build next.
ONE_PASS = ("[worker judgement] Report every finding you can establish in this one pass, grouped by "
            "pattern with every site listed, because no check can know what a review left out.")
# A task that cannot be done as written is the task's defect, not the worker's: handing it in ends
# the run there, and the orchestrator that wrote the task gets the sentence back instead of a
# reviewer's verdict on work nobody could do.  A question goes the same way, as the summary
# reaches nobody who answers it.
# A file its words rule out is no such defect: of 20 tasks handed back over one and merged later
# (1-23 Dec 2026), 15 were relaunched to change that very file.  A `files:` line still holds.
BLOCKED = ("[checked by ak: tests/test_executor_text_ignored.py] ak sends a turn ending without "
           "`ak hand-in done` straight to checks and review.\n"
           '[worker judgement] Use `ak hand-in blocked "<why>"` only for an impossible task or a '
           "question only its author can answer, because no check can tell. A file it rules out is "
           "neither: change it, saying so.")
# The reviewer supplies evidence; the loop weighs it outside the reviewer's editable copy.
# The owner wants faults at rare edges found and fixed (25 Dec 2026: "it really makes like the
# software bulletproof"), so no count of rounds or tokens alone loosens this gate.
GATE = ("[worker judgement] Hand in a **blocking** finding only for what a command can show "
        "fails: a correctness defect in the task's outcome, asked-for work missing among them, a "
        "safety, security or data-loss risk, or a check the executor weakened or skipped that the "
        "task did not ask for. Give a realistic case, expected and actual results, impact, "
        "and the task requirement or concrete correctness risk. Design preferences, complexity, "
        "scope and naming are what a note is for, because failure alone cannot justify an "
        "expectation.\n"
        "[worker judgement] A changed line can locate lost protection. Its absence alone cannot "
        "prove it. Name the behaviour left unprotected. Show an observable consequence or "
        "cite an explicit contractual requirement. Before accepting test removal, verify the "
        "requirement was retired or replay a historical or representative fault per distinct case. "
        "Both original and remaining tests must catch it. Keep uncertain cases because a green "
        "suite and no recorded failures cannot prove redundancy.\n"
        "[checked by ak: tests/test_key_a_quote_never_blocks.py] ak weighs "
        "`ak hand-in finding path:line \"what\" \"why it matters\" --run 'command'` for a blocking "
        "finding and `--quote 'lines from that file'` for a note: a quote never blocks.\n"
        "[checked by ak: tests/test_proof_weighed.py] ak replays each finding's command on a clean "
        "checkout of the commit and on the base with the new tests overlaid (scratch: workspace "
        "only): one that passes, hangs or cannot run is a note, and one failing on base too, with "
        "that exit and the same words printed (those your run and ak's differ in aside), is a follow-up "
        "unless it is at a changed line, cites what the task asks for or passes on the commit the "
        "last review judged, with no newer base taken in since.\n"
        "[worker judgement] A **follow-up** is fixed after the merge: a defect of a kind that would "
        "fail a round, with that same evidence, that existed before this task (prove that with "
        "`--before 'base or ancestor commit, or verbatim lines from the named file at base'`). Hand "
        "it in with `ak hand-in follow-up path:line \"what\" \"why it matters\" --run 'command'`, "
        "because no check can tell which old defect is worth fixing.\n"
        "[checked by ak: tests/test_key_a_caused_follow_up_blocks.py] ak replays a follow-up "
        "handed in without `--before` on a clean checkout of the commit and on the base (scratch "
        "has none and drops it): one failing on the commit and passing on base is weighed as a "
        "finding, since this change caused it.\n"
        "[checked by ak: tests/test_followup_runs.py] ak re-runs each `--before` proof on base and "
        "drops into Notes a follow-up it does not prove.\n"
        "[checked by ak: tests/test_hand_in.py] ak derives the verdict at `ak hand-in done`: FAIL "
        "from any finding that stays blocking, otherwise PASS, however long the follow-ups list is.")
# A repository whose AGENTS.md says `users: real` ships a new feature hidden until the owner
# turns it on for everyone, so its reviewer holds one more finding blocking, as its builder and
# fixer hear (`turns.call_retrying`).
REAL_USERS = ("[worker judgement] This repository has real users: new user-visible behaviour (something a user can "
              "do that they could not before; an improvement to an existing feature is not) that "
              "is not behind the project's feature switch, or is on for anyone but the owner by "
              "default, is also a blocking finding, because no check can tell new behaviour from "
              "an improvement.")
# The commit a turn's `users:` line is read at, handed in the turn's env like the findings
# path and taken out of it before the harness starts.
BASE_ENV = "AK_USERS_BASE"


def users_declared(workspace, base=None, *, env=None):
    """The `users:` answer, `real` or `none`, or None until the owner is asked.

    Read at `base`, the target the work lands on, as `gitcall.declared_suite` reads `tests:`:
    a branch cannot switch off the rule its own review is held to, and the `users: real` it
    adds holds once it has merged.  A workspace with no base, a scratch
    run's, says it as written.  Read as the YAML scalar it is: `users: "real"  # launched in
    May` says `real`, and a comment or quotes left on the word would quietly drop the
    reviewer's rule for it.
    """
    from . import gitcall
    value = (gitcall.declared_at(workspace, base, "users", env=env) if base
             else gitcall.declared(workspace, "users"))
    value = re.sub(r"(^|\s)#.*", "", value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1].strip()
    return value or None
# The owner's own words for how much to build and how, in every executor and fixer.
LEAST = ("[worker judgement] Minimum change that solves the task completely; the best part is no part. "
         "Less is more, and the best process is no process: brutal elimination, the least possible steps. "
         "Nothing that exists is sacred and nothing from the past counts as truth: rebuild from "
         "scratch when that is best. Make it beautifully simple, intuitive and natural, so nobody "
         "needs a manual. Make it as if the system had been designed for it: each piece of knowledge "
         "in one home, in code, tests and comments rather than prose; no special case inside general "
         "code; nothing callers must do that a module could; and what the change makes dead deleted, "
         "because no check sees a simpler change.")
# 24 Oct 2026: an ATLAS builder ran its repository's whole suite, 7,417 tests, in one 3-hour
# command on a host already swapping; the gate runs that suite itself, once.
SUITE = ("[worker judgement] Follow repository requirements. Use temporary probes for one-off proof. "
         "Extend existing tests for lasting gaps. Never run the repository's `tests:` suite or "
         "a large share of it, because ak runs it.")
SUMMARY = ("[worker judgement] End with `## Summary` covering changes, verification and open issues "
           "because no check requires it.")
REVIEW_COPY = ("[checked by ak: tests/test_reviewer_edits_never_land.py] ak reviews in an isolated copy, "
               "archives and undoes edits; they never reach the branch.")
TIMEOUT = 124       # what a turn killed for running past its limit exits with, as `timeout(1)` does
KILL_GRACE = 5      # how long a killed process group is given to go quietly before SIGKILL
RUN_MARKER = "AGENTKIT_RUN"   # every process of a run carries its directory path
LAUNCHED = "launched"   # in a run's directory: its time is when a worker last went (`gate._starting`)
MARK_KILL_GRACE = 10   # how long marked processes get to go quietly after TERM before KILL
ACTIVITY_POLL = 1   # file-backed harness output has no portable readiness notification
BOX_START = 300     # seconds a box may take to come up before silence counts regardless
AUTH_CAP = 20       # the `auth` verb reads a file; one still silent after this is not answering
AUTH_GRACE = 60     # a turn that was over this fast and said nothing never reached the model
STDERR_CHUNK = 64 * 1024   # how much of a turn's diagnostics is held in memory while scanning
_POPEN = subprocess.Popen


def run_marker(run_id):
    """The run directory keeps equal ids in different ak homes distinct on one host."""
    return str(config.RUNS / run_id) if run_id else None


class LoginExpired(Exception):
    """This harness cannot authenticate: the turn never ran, or never reached the model.

    Not a transport death and not a refusal.  Nothing can be retried until somebody logs in
    again, so this travels up instead of spending the twenty-minute silence window and the
    three attempts an outage is owed, and the loop parks the run where the tick picks it up
    the moment that harness's `auth` verb passes.  The conversation the parked turn left
    behind travels with it, so the resume continues it rather than opening a new one.
    """

    def __init__(self, harness, why, session=None):
        super().__init__(f"{harness} login expired: {why}")
        self.harness, self.why, self.session = harness, why, session


def auth_ok(harness, seat=False, run_id=None, account=None, provider=None):
    """Whether that harness can authenticate right now, and the one line it said about it.

    `run_id` marks the probe as that run's own, so detached descendants die with the run
    like any other child; a probe with no run to name runs unmarked, as before.  `account`
    asks about that one of its provider's logins (`config.account_env`), never another's.
    `provider` asks about that provider's, on a harness that runs several providers' models
    (OpenCode); none named asks about every provider the config runs on that harness, each
    needing its own, so a question about the harness as a whole -- a run parked on a login --
    is never answered yes by another provider's login.

    `seat` asks about the interactive login instead of a headless turn's.  They are two
    logins wherever a harness has a worker credential of its own, and they expire apart: a
    box whose workers are fine on a long-lived token can still have a seat showing
    `Please run /login`, and answering the seat with the worker's token would hide exactly
    the thing this is here to catch.  A harness with one login answers both the same.

    Three answers, not two.  `adapters/<h>.sh auth` answers in one line: exit 0 and where
    the token is, which is True, or exit 1 and why there is none, which is False.  Anything
    else did not answer at all and is None -- an adapter that declares no `auth` verb exits
    2 on it, one that cannot be run says nothing, one that fell over says a page, one that
    exited 0 in silence said nothing about a token.  The line is required on both codes and
    not only on one: a crashing adapter exits 1, and parking every run of the night on a
    traceback would be a worse failure than the one this is here to stop -- but a malformed
    adapter exits 0 just as easily, and a `yes` nobody said is what lifts a card the owner
    still has to act on and restarts work nothing has authenticated.

    None is not a yes.  A turn is launched on it, because that is exactly what happened
    before this verb existed -- but nothing an answer earned is undone by one: a card stays
    up, a parked run stays parked, and a login episode ends only on a `yes`.  An adapter
    that is briefly unrunnable is not somebody logging back in.
    """
    try:
        adapter = config.adapter(harness)
    except config.Error:
        return None, ""
    env = config.child_env()
    if run_id:
        env[RUN_MARKER] = run_marker(run_id)
    else:
        # no run to name means unmarked, even inside a run whose marker the child
        # would otherwise inherit -- a login probe is nobody's to sweep.
        env.pop(RUN_MARKER, None)
    if account is not None:
        env.update(config.account_env(account))
    if provider is None:
        try:
            named = config.harness_providers(config.load(), harness)
        except config.Error:
            named = []       # no config to read: the adapter answers for any login it has
    else:
        named = [provider]
    env.update(config.provider_env(named))
    try:
        # `input` rather than DEVNULL: the adapter gets a stdin that is closed at once, and
        # asking it a question opens no file of its own on a machine watching for that.
        done = subprocess.run([str(adapter), "auth"] + (["seat"] if seat else []), input="",
                              capture_output=True, encoding="utf-8", errors="replace",
                              timeout=AUTH_CAP, env=env)
    except (OSError, subprocess.SubprocessError):
        return None, ""
    # Both streams together, never one or the other: an adapter that answered on stdout and
    # also said something on stderr has said two things, and two things is not one line.
    said = [line.strip() for line in (done.stdout + done.stderr).splitlines() if line.strip()]
    if len(said) == 1 and done.returncode in (0, 1):
        return done.returncode == 0, said[0]
    return None, said[-1] if said else ""


def auth_scanner(harness):
    """A resumable scan of one turn's diagnostics for that harness's own logout words.

    Answers the `[auth] signatures` the babysitter reads off a seat's screen, in the one
    place a headless turn can put them.  A turn that said this never reached the model,
    whatever its exit code was and however long it took to say so.

    The whole log, not its tail: a harness that said it was logged out and then printed a
    page of its own unwinding would hide the one line that explains the turn.  And only what
    has been appended since the last look, keeping the longest signature of overlap so a
    match across two reads is still one -- because the watchdog calls this about once a
    second while the turn is still running, which is what lets a harness that said it was
    logged out and then hung end at once instead of spending the whole silence window.
    """
    from . import watch     # here, not at the top: the babysitter imports this module
    marks = [(mark, mark.lower()) for mark in watch.auth_expiry(harness)[2]
             if isinstance(mark, str) and mark]
    keep = max((len(mark) for mark, _ in marks), default=1) - 1
    read, carry = 0, ""

    def seen(out_dir):
        """The signature this turn has written by now, or None.  Resumes where it left off.

        The offset and the overlap only move together, and only once a read has reached the
        end: a look that failed part way leaves both where the last whole one put them, so
        the next look reads the same bytes again rather than joining two that never met.
        """
        nonlocal read, carry
        if not marks:
            return None
        try:
            with (Path(out_dir) / "stderr.log").open(encoding="utf-8", errors="replace") as fh:
                fh.seek(read)
                said, chunk = carry, fh.read(STDERR_CHUNK)
                while chunk:
                    said = (said + chunk).lower()
                    found = next((mark for mark, low in marks if low in said), None)
                    if found:
                        return found
                    said = said[-keep:] if keep else ""
                    chunk = fh.read(STDERR_CHUNK)
                read, carry = fh.tell(), said
        except (OSError, ValueError):
            return None
        return None

    return seen


def said_nothing(out_dir):
    """Whether the harness streamed no event at all: an empty or absent event log."""
    try:
        return not (Path(out_dir) / "events.jsonl").read_text(errors="replace").strip()
    except OSError:
        return True


PREAMBLES = {
    "executor": (
        "You are the executor.\n"
        "[checked by ak: tests/test_key_worker_box_credentials.py] ak hides every credential "
        f"from a turn: only ak pushes.\n{SUITE}\n{LEAST}\n{SUMMARY}\n{BLOCKED}"),
    "reviewer": (
        f"You are the reviewer.\n{REVIEW_COPY}\n"
        "[worker judgement] Run whatever is needed to prove or dismiss a finding, except "
        "done-when commands, the repository's `tests:` suite, and checks marked deferred, "
        "because no check yet stops a review that runs them.\n"
        f"{GATE}\n"
        # only a task review has a task to cite (`hand_in.checked`)
        "[checked by ak: tests/test_delivery_claim_text.py] ak marks a `--run` finding's "
        "`--requirement 'one line of the task'` present only where those exact characters stand "
        "on a line of the task, and unverified for the fixer to challenge otherwise; what is "
        "present, `## Decided` aside, blocks though base lacks it too.\n"
        "[worker judgement] Cite the task's words with `--requirement` for a finding that rests "
        "on them, and hand in a command alone only for a concrete correctness, safety, security "
        "or data-loss risk, because no check can tell which one a finding rests on.\n"
        f"{ONE_PASS}"),
    "fixer": f"You are the executor, continuing.\n{SUITE}\n{LEAST}\n{SUMMARY}\n{BLOCKED}",
    "reviewer-pr": f"You are the reviewer of a pull request by another author.\n{REVIEW_COPY}\n{GATE}\n{ONE_PASS}",
    # the same three roles for a run with no repository, which the turn's context describes
    "executor-scratch": f"You are the executor.\n{LEAST}\n{SUMMARY}\n{BLOCKED}",
    "fixer-scratch": f"You are the executor, continuing.\n{LEAST}\n{SUMMARY}\n{BLOCKED}",
    "reviewer-scratch": (
        "You are the reviewer.\n"
        "[worker judgement] Read-only: do not edit files under review, because no box yet holds "
        "a scratch workspace read-only for its review.\n"
        "[worker judgement] Run whatever is needed to prove or dismiss a finding, except "
        "done-when commands, because no check yet stops a review that runs them.\n"
        f"{GATE}\n{ONE_PASS}"),
}


def _lineage():
    """This process and every ancestor, walked by ppid from /proc.

    A sweep names a run by the marker its processes carry, and the process asking for
    the sweep is inside that run as often as not: it and everything above it carry the
    same marker.  They are not what the sweep is for.  Signalling them ends the run
    that asked.  The walk stops at an unreadable row, pid 0, or a cycle.
    """
    lineage, pid = set(), os.getpid()
    while pid and pid not in lineage:
        lineage.add(pid)
        stat = host.proc_stat(pid)
        if stat is None or stat.ppid <= 0:
            break
        pid = stat.ppid
    return lineage


def marked_pids(run_id, exact=False):
    """Every pid carrying the given marker or below it, except this process and its ancestors.

    A kill from inside a run must not take the run that asked for it.
    """
    if not run_id:
        return []
    skip = _lineage()
    return [pid for pid in run_pids(run_id, exact=exact) if pid not in skip]


def run_pids(run_id, exact=False):
    """Every pid carrying the given marker or below it, including this process and its ancestors.

    Found by scanning /proc/*/environ, so a child that left its process group -- setsid,
    a double fork, a harness that starts each shell command as its own session leader --
    is still one of the run's. Entries are matched whole, so one run marker
    is never a prefix of another's -- except below a slash: `<marker>/suite` is the run's
    own suite, so a sweep of the run ends it too, while a sweep of the suite ends only
    the suite.  `exact` matches only the marker itself: a failed turn's cleanup ends
    the turn's own leftovers while the suite running beside it keeps going.
    Unreadable rows -- a process that just exited,
    another user's -- are skipped, never fatal.
    """
    if not run_id:
        return []
    want = f"{RUN_MARKER}={run_id}".encode()
    prefix = want + b"/"
    try:
        entries = [entry for entry in os.listdir("/proc") if entry.isdigit()]
    except OSError:
        return []
    found = []
    for entry in entries:
        pid = int(entry)
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                env = fh.read()
        except OSError:
            continue
        # Most processes belong to other runs. Only a possible match needs its entries split.
        if want not in env:
            continue
        for part in env.split(b"\0"):
            if part == want or (not exact and part.startswith(prefix)):
                found.append(pid)
                break
    return found


def kill_marked(run_id, grace=MARK_KILL_GRACE, log=None, exact=False):
    """End every process carrying the run's marker: TERM to all of it, then KILL after `grace`.

    The scope's backstop, and the plain host's only net: what a run started is found by its
    environment, not by its parent or its group, so nothing detached outlives the run.  The
    caller and its ancestors are not part of that, whatever marker was given -- `marked_pids`
    leaves them out -- so the loop's own end-of-run sweep still ends every process the run
    started.  One sweep ends the run's sub-marked processes too (`<marker>/suite`), so no sweep
    of a run can miss its suite; `exact` sweeps only the marker itself, for a failed turn's
    cleanup while the suite beside it keeps running.  Polls for the exits and returns
    early; True when nothing marked is left.  An exiting process drops its environment
    before it exits, so one seen marked is left until its stat reads exited or its pid
    names another process.  Never raises: a cleanup that fails leaves the next one to act.
    """
    if not run_id:
        return True
    seen = {}

    def left():
        for pid in marked_pids(run_id, exact=exact):
            stat = host.proc_stat(pid)
            if stat is not None:
                seen[pid] = stat.start
        return [pid for pid, start in seen.items()
                if (stat := host.proc_stat(pid)) is not None
                and not stat.exited and stat.start == start]

    marked = left()
    if not marked:
        return True
    for pid in marked:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    # The deadline is read after each scan, so KILL goes only to pids the last scan saw
    # still the process that was marked: a pid reused during the sleep is not the run's.
    deadline = time.monotonic() + grace
    while (marked := left()) and time.monotonic() < deadline:
        time.sleep(0.2)
    if not marked:
        return True
    for pid in marked:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    deadline = time.monotonic() + 2
    while (marked := left()) and time.monotonic() < deadline:
        time.sleep(0.2)
    if not marked:
        return True
    if log is not None:
        log(f"WARN {run_id}: still alive after KILL: {marked[:5]}; the next cleanup acts again")
    return False


def within_declared_timeout(pid):
    """Whether a live `timeout N` at or under that pid is still inside its N seconds.

    A command started under `timeout` has said how long it may take, however little it prints:
    `| tail` hides a slow test's output, and its silence is no hang before that bound."""
    from . import watch     # here, not at the top: the babysitter imports this module
    return declared_in(host.PROC, watch.descendants(pid))


def declared_in(proc, pids):
    """Whether any of those pids, read in that /proc, is a `timeout N` still inside its N seconds."""
    for pid in pids:
        try:
            argv = (proc / str(pid) / "cmdline").read_bytes().decode(errors="replace").split("\0")
        except OSError:
            continue
        seconds = timeout_seconds(argv)
        if seconds and (age := host.process_age(pid, proc)) is not None and age < seconds:
            return True
    return False


def timeout_seconds(argv):
    """The duration `timeout(1)` was given in that argv, or None for any other command or none."""
    if not argv or Path(argv[0]).name != "timeout":
        return None
    words = iter(argv[1:])
    for word in words:
        if word in ("-k", "-s", "--kill-after", "--signal"):
            next(words, None)       # the option's value is the next word
        elif word.startswith("-") and word != "--":
            continue
        else:
            duration = next(words, "") if word == "--" else word
            found = re.fullmatch(r"(\d+\.?\d*|\.\d+)([smhd]?)", duration)
            return found and float(found[1]) * {"": 1, "s": 1, "m": 60, "h": 3600,
                                                "d": 86400}[found[2]]
    return None


def kill_group(proc, run_id=None):
    """Take down the whole process group -- and, where the run is named, its marker.

    SIGTERM first, so a harness can still close its session file, then SIGKILL for whatever
    ignored it -- the test runner, the compiler, the git it left behind.  The group is named
    before any wait: reaping the leader takes its pid, and the group's name with it.  The
    group is never the whole of it: a child that left the group is still the run's, so where
    the child's marker names the run, every process carrying exactly it is ended too, except
    this process and its ancestors -- a killed turn's cleanup, never the suite beside it.
    """
    try:
        group = os.getpgid(proc.pid)
    except OSError:
        return
    if group == os.getpgid(0):
        # Popen has returned but the child has not reached setsid yet: the id still names our
        # own group, and TERM/KILL to it would take down this run instead of the child.
        return
    try:
        os.killpg(group, signal.SIGTERM)
    except OSError:
        return
    try:
        proc.wait(timeout=KILL_GRACE)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(group, signal.SIGKILL)
    except OSError:
        pass
    if run_id:
        kill_marked(run_id, exact=True)


def _session_class(popen, defer):
    """Keep preparation interruptible, then hold Ctrl-C through fork and PID assignment."""
    if not isinstance(popen, type) or not issubclass(popen, _POPEN):
        return popen

    class LastPath:
        def __init__(self, value):
            self.value = value

        def __fspath__(self):
            path = os.fspath(self.value)
            signal.signal(signal.SIGINT, defer)
            return path

    def fork_exec(args, executables, close, keep, cwd, *rest):
        # CPython converts argv then cwd inside fork_exec. At the last conversion
        # we can still protect the PID even when a debugger suppresses profiling.
        if cwd is None:
            args = [*args[:-1], LastPath(args[-1])]
        else:
            cwd = LastPath(cwd)
        return subprocess._fork_exec(args, executables, close, keep, cwd, *rest)

    # Bind the hook to this launch alone. A global patch would affect concurrent
    # subprocesses. Popen's public arguments and audit event stay unchanged.
    class Session(_POPEN):
        _execute_child = FunctionType(_POPEN._execute_child.__code__, dict(vars(subprocess), _fork_exec=fork_exec))

    return Session if popen is _POPEN else type("Launch", (popen, Session), {})


def limited(cmd, limit, *, silence=None, activity=None, heartbeats=(), output=None,
            on_timeout=None, abort=None, stop=None, quiet=None, declared=within_declared_timeout,
            began=None, on_spawn=None, on_child=None, on_wait=None, spare=None, **kwargs):
    """Run a process group until it exits, goes silent, reaches an optional ceiling, or
    says something that means it will never finish.

    Returns (exit code, captured output, killed). `activity` is the output file the
    command or harness writes directly, so even output without a newline counts and
    the watcher can see progress while communicate waits. A killed group keeps its
    partial output and reads TIMEOUT, distinct from a command that exits 124 itself.

    Adapters write regular files, whose readiness cannot tell us when more output
    arrives. A one-second stat poll resets the silence window without rearming a
    timer for every event; it is cheap enough to share with the ceiling check.
    The external ladder allows this observation delay and TERM cleanup to finish
    before intervening, so this watchdog can preserve the reason for the stop.
    `on_child(pid)` gets the child's PID before `on_spawn()`, even if it already exited,
    except for a helper piece streaming a merged log, which announces only at admission.
    Only a launch listening for that notice calls `on_wait()` before `on_spawn()`.
    If the watchdog can't start a thread, `spare(watch)` can lend it one and return its join.
    `on_timeout(reason, pid)` runs before any signal, while the command's children
    can still be read for the stop diagnostic.

    `abort` is asked on the same poll and outranks both windows: a harness that has already
    said it cannot authenticate is not going to finish, and waiting out the silence window
    for one that keeps emitting events -- or never emits another -- is the whole of what
    this is here to stop.  It must be cheap and must not raise.

    `declared(pid)` says whether a command the process runs is inside the timeout it declared,
    which holds off silence: `within_declared_timeout` reads the tree under the pid, a box its own
    /proc (agentkit/box.py), a turn on a machine asks the machine (agentkit/machine_turn.py).

    `began()`, for a command a box starts, says the box is up.  Silence is the command's, and
    counts from then: on a busy host the box alone can outlast a short limit.  One still not up
    after `BOX_START` seconds goes silent like anything else, so a stuck box cannot hang a turn.

    `heartbeats` are the `type`s of JSON lines that only say a tool is still running: with any,
    only a whole line of another kind counts as activity, so a hung tool call heartbeating
    away still goes silent.

    `stop(process, grace)` can own TERM/KILL cleanup when a wrapper encloses the command.
    `quiet`, a list, gets the longest the command went without writing to `activity`, in
    seconds, its start and end included, where the watchdog let it run to its end.

    Where the child was given an environment that carries AGENTKIT_RUN, a kill ends every
    process carrying exactly it, however detached -- never only the child's own process
    group, never the suite beside it, and never this process or its ancestors.
    A plain inherited environment names no run, and
    neither does a copy of this process's own marker: both are the run this process is
    inside, and the kill stays with the child's session.
    """
    from . import gitcall, piece_activity

    def written():
        try:
            stat = Path(activity).stat()
            return stat.st_size, stat.st_mtime_ns
        except (OSError, TypeError):
            return None

    at, rest, said = 0, b"", 0

    def heard():
        """What `written` says, or with heartbeats the count of whole lines that are not one."""
        nonlocal at, rest, said
        if not heartbeats:
            return written()
        try:
            with open(activity, "rb") as fh:
                if fh.seek(0, os.SEEK_END) < at:
                    at, rest = 0, b""                   # rewritten from its start
                fh.seek(at)
                lines = (rest + fh.read()).split(b"\n")
                at = fh.tell()
        except (OSError, TypeError):
            return said
        rest = lines.pop()
        said += sum(1 for line in lines if line.strip() and not heartbeat(line))
        return said

    def heartbeat(line):
        try:
            event = json.loads(line)
        except ValueError:
            return False
        return isinstance(event, dict) and event.get("type") in heartbeats

    previous = heard()
    clock = getattr(gitcall._RUN_CONTEXT, "check", time).monotonic
    started = clock()
    # Only an environment this call handed the child names a run to clean up.  Nothing
    # passed, or a dict that still carries this process's own marker, means the child
    # is inside the caller's run, and ending that run would take the caller with it.
    child_env = kwargs.get("env")
    run_id = child_env.get(RUN_MARKER) if isinstance(child_env, dict) else None
    # A dict that merely copies this process's environment still carries the run
    # this process is inside.  That marker was not handed to the child as its own
    # run, and sweeping it would take the siblings of this process with it.
    if run_id and run_id == os.environ.get(RUN_MARKER):
        run_id = None
    expired, finished = threading.Event(), threading.Event()
    proc = join = None

    def end():
        if stop is None:
            kill_group(proc, run_id)
        else:
            stop(proc, KILL_GRACE)

    def spawn(argv, *, popen=None, **kw):
        nonlocal proc
        popen = popen or subprocess.Popen
        handler = signal.getsignal(signal.SIGINT)
        pending = []

        def defer(*args):
            pending.append(args)

        if callable(handler) and threading.current_thread() is threading.main_thread():
            popen = _session_class(popen, defer)
        try:
            gitcall.check_integration()
            proc = popen(argv, start_new_session=True, **kw)
        finally:
            if signal.getsignal(signal.SIGINT) is defer:
                signal.signal(signal.SIGINT, handler)
                for args in pending:
                    handler(*args)
        return proc

    launched = threading.Event()
    admission_lock = ended = None

    def notify(pid):
        nonlocal admission_lock
        # Only admission calls back after launch, while the watchdog is watching.
        if not launched.is_set() or limit is None and silence is None:
            return on_child(pid)
        admission_lock = threading.Lock()
        try:
            on_child(pid)
        finally:
            ended_during_admission()

    def ended_during_admission():
        # Whichever comes first, the deadline or the callback's return, checks once
        # while the reader still owns both the pipes and the unreaped child.
        nonlocal ended
        if admission_lock is None:
            return False
        with admission_lock:
            if ended is None:
                ended = not expired.is_set() and client_finished()
            return ended

    def client_finished():
        # Admission can hold up the reader after ssh exits. Leave its status and any
        # queued bytes for the reader, and count writers inherited by descendants.
        try:
            status = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if status is None or status.si_pid != proc.pid:
                return False
            pipes = [proc.stdout.fileno()]
            if proc.stderr is not None:
                pipes.append(proc.stderr.fileno())
            poller = select.poll()
            for fd in pipes:
                poller.register(fd, select.POLLHUP)
            events = dict(poller.poll(0))
            return all(events.get(fd) == select.POLLHUP for fd in pipes)
        except (AttributeError, MemoryError, OSError, TypeError, ValueError):
            return False

    def watch_output():
        launched.wait()
        last, seen, longest, held, bound = started, previous, 0, started, False
        starting = began is not None
        while not finished.is_set():
            now = clock()
            current = heard()
            if current != seen:
                longest = max(longest, now - last)
                last, seen, bound = now, current, False
            if starting:
                last = now
                try:
                    starting = not began() and now - started < BOX_START
                except OSError:     # the box's own directory closed: only its command can do that
                    starting = False
            if silence is not None and now - last >= silence:
                # A bound ends between the last scan that found it and the first that finds it
                # gone, a poll and a slow scan of the process table apart on a busy host: silence
                # counts from that first scan's end, never from before the bound's.
                was, bound = bound, declared(proc.pid)
                if was or bound:
                    held = clock()
            reason = ("abort" if abort is not None and abort() else
                      "ceiling" if limit is not None and now - started >= limit else
                      "silence" if silence is not None and now - max(last, held) >= silence
                      else None)
            if reason in ("ceiling", "silence") and ended_during_admission():
                break
            # a check that takes a while (a machine asked over ssh) can outlast the command: one
            # that ended meanwhile is not stopped
            if reason and not finished.is_set():
                expired.set()
                try:
                    if on_timeout is not None:
                        on_timeout(reason, proc.pid)
                finally:
                    end()
                return
            remaining = [ACTIVITY_POLL]
            if limit is not None:
                remaining.append(limit - (now - started))
            if silence is not None:
                remaining.append(silence - (now - max(last, held)))
            finished.wait(min(remaining))
        if quiet is not None:
            quiet.append(max(longest, clock() - last))

    try:
        announce = notify if isinstance(cmd, piece_activity.Command) and on_child is not None else on_child
        announce, on_wait, chunks = piece_activity.launch(spawn, cmd, announce, output,
                                                         on_wait=on_wait, **kwargs)
        # Claim the watchdog's thread before the launch callbacks use the spare.
        # Don't reap the child until the callbacks have bound its PID.
        if limit is not None or silence is not None or abort is not None:
            monitor = threading.Thread(target=watch_output)
            join = monitor.join
            try:
                monitor.start()
            except RuntimeError:
                if spare is None or monitor.ident is not None:
                    raise
                join = spare(watch_output)
        if announce is not None:
            announce(proc.pid)
        if on_wait is not None:
            on_wait()
        if on_spawn is not None:
            on_spawn()
        launched.set()
        if output is None:
            out, _ = proc.communicate()
        else:
            # Keep the pipe open until descendants close it too. Redirecting directly
            # to the file would let a shell that backgrounds its child pass at once.
            with proc.stdout:
                for chunk in chunks:
                    output.write(chunk)
                    output.flush()
            proc.wait()
            out = ""
    except BaseException:
        if proc is None:
            raise
        # The group has its own session, so an interrupted caller must stop it too.
        end()
        try:
            proc.communicate(timeout=KILL_GRACE)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
        raise
    finally:
        finished.set()
        launched.set()
        if join is not None:
            try:
                join()
            except RuntimeError:
                pass
    killed = expired.is_set()
    return (TIMEOUT if killed else proc.returncode), out or "", killed


def boxed(cmd, limit, *, env, cwd, cpu=None, used=None, times=None, frozen_times=None, only=None,
          failed=None, ran=None, started=None, flaky=None, absent=None, offline=False,
          worktree_view=False, first=None, reporting=nullcontext, whole=None, ready=None, **kwargs):
    """The check watchdog and status, with worker walls and throwaway HOME writes.

    `first`, a shell line, goes before the command, and both see a throwaway copy of the checkout
    at `cwd` and its Git storage: what either writes there goes with the box. One that fails
    raises what it said.

    `cpu`, a list, gets the CPU seconds the command's processes needed, where the box says, and
    the seconds the box ran, a pair; `used`, a dict, what the command used (`box.reaped`),
    where the box says.
    `failed`, a list, gets the tests the command named as failed, one per line in the file
    `AK_FAILED` names, `ran` those it named as run, in `AK_RAN`'s, repeats too
    unless killed, `started` those it named in `AK_STARTED` where it writes `AK_RAN` only on completion, `flaky` those it named as
    failing, then passing on a re-run, in `AK_FLAKY`'s, and `absent` those it named as not
    there, in `AK_NOT_THERE`'s, as it went: a killed one's too, as what it had begun and not
    ended is what hung (`gate.unfinished`). `whole`, a dict, gets the time the command ended as
    `finished_at`, as `ran` each name in its `AK_RAN`, repeats too, where that can be read, and
    as `reading` the seconds that took.
    `only`, test names, go one per line into the file `AK_ONLY` names, for a command that runs
    just those, and `times`, the test-times record a suite cuts its shares from, into the file
    `AK_TIMES` names: a variable holds no more than 131,072 bytes. `frozen_times`, offline only and never with `times`, mounts those exact UTF-8
    bytes read-only at a box-controlled `AK_TIMES` path. `offline` runs it in a network of its
    own, holding only loopback; `worktree_view`, then, shows it `cwd` under `config.WT`.
    `ready`, given the environment the command gets once the box is set up, answers the seconds
    it has in place of `limit`, or raises to launch nothing."""
    from . import gitcall, piece_activity
    if times is not None and frozen_times is not None:
        raise ValueError("times and frozen_times cannot both be set")
    box._frozen_bytes(frozen_times, offline)
    with record.scratch(Path(kwargs["activity"]).parent) as out_dir:
        named = {key: (Path(out_dir) / key, into)
                 for key, into in (("AK_FAILED", failed), ("AK_RAN", ran), ("AK_FLAKY", flaky),
                                   ("AK_NOT_THERE", absent), ("AK_STARTED", started))
                 if into is not None}
        env = {**env, **{key: str(path) for key, (path, _) in named.items()}}
        report = Path(out_dir) / "AK_RAN"
        if whole is not None:
            env = {**env, "AK_RAN": str(report)}
        listed = Path(out_dir) / "only-tests"
        if only is not None:
            listed.write_text("".join(f"{test}\n" for test in only), encoding="utf-8")
            env = {**env, "AK_ONLY": str(listed)}
        if times is not None:
            timed = Path(out_dir) / "AK_TIMES"
            # Each parallel check's thread can retain a buffer as large as its biggest write.
            block = io.DEFAULT_BUFFER_SIZE
            if isinstance(times, str) and len(times) > block:
                with timed.open("w") as stream:
                    for start in range(0, len(times), block):
                        stream.write(times[start:start + block])
            else:
                timed.write_text(times)
            env = {**env, "AK_TIMES": str(timed)}
        said = Path(out_dir) / "first"
        if first is not None:
            # Same-size revisions can share a timestamp, making ignored bytecode look valid.
            env = {**env, "PYTHONPYCACHEPREFIX": str(Path(out_dir) / "pycache")}
            script = Path(out_dir) / "first.sh"
            script.write_text(first)
            # Run as a child bash -e: bash ignores set -e inside $(...) || ...
            cmd = ["bash", "-c",
                   's=$1; shift; out=$("$BASH" -e "$s" 2>&1); rc=$?; '
                   'if [ "$rc" -ne 0 ]; then printf "%s" "$out" > "$0"; exit "$rc"; fi; exec "$@"',
                   str(said), str(script), *cmd]
        with box.command(cmd, env, out_dir, cwd=cwd, home_overlay=True, thrown=first is not None,
                         drain=True, offline=offline, frozen_times=frozen_times,
                         worktree_view=worktree_view) as (cmd, env, spawn), reporting():
            with piece_activity._optional():
                if launching := getattr(kwargs.get("on_child"), "launching", None):
                    launching(cmd)
            check = getattr(gitcall._RUN_CONTEXT, "check", None)
            def oom_kills():
                return host._oom_kill_count(host.process_cgroup()) + (check.oom_kills() if check else 0)
            began, kills = time.monotonic(), oom_kills()
            if check:
                cmd = check.launch(cmd)
            if ready is not None:
                limit = ready(env)
            code, text, killed = limited(cmd, limit, env=env, cwd=cwd, **spawn, **kwargs)
            if oom_kills() > kills:
                box.spilled(cwd).touch()
            if cpu is not None and (spent := box.cpu_seconds(out_dir)) is not None:
                cpu.append((spent, time.monotonic() - began))
            if used is not None:
                used.update(box.used(out_dir))
            if not killed:
                # Bubblewrap exits 1 when it cannot build the box. Without the supervisor's
                # report that is no exit of the command: it never started, the shell's 126.
                code = box.returncode(out_dir, 126 if code == 1 else code)
                if code == 126 and not (Path(out_dir) / box.PROCESSES).exists():
                    message = box.launch_error(out_dir, env)
                    if first is not None:
                        raise config.Error(f"could not prepare a copy of {cwd}: {message.strip()}")
                    if kwargs.get("output") is not None:
                        kwargs["output"].write(message.encode())
                        kwargs["output"].flush()
                    else:
                        text += message
                elif said.is_file() and not said.is_symlink():
                    detail = said.read_text(errors="replace").strip() or f"exit {code}"
                    raise config.Error(f"could not prepare a copy of {cwd}: {detail}")
        if whole is not None:
            # Reading what it reports is no part of the command's time, nor can it fail the check.
            whole["finished_at"], began = time.time(), (check or time).monotonic()
            with suppress(OSError):
                whole["ran"] = names(report, repeated=True)
            whole["reading"] = (check or time).monotonic() - began
        for key, (path, into) in named.items():
            if killed:
                # Only names AK_ONLY can carry can be retried after a silence stop.
                from . import suite_times
                into.extend(filter(suite_times.runner_path, names(path)))
            else:
                # A test run twice is no clean run of it (`suite_times.selected_ran`).
                into.extend(names(path, repeated=key == "AK_RAN"))
    return code, text, killed


def parse_names(raw, repeated=False):
    """The tests a suite named in one of ak's report files (`AK_RAN` and its kin), one a line,
    ended by LF or CRLF alone: any other break is part of its name, so one name never counts as
    two tests run.  Each once, or as often as named with `repeated`, and as written, keeping
    exact UTF-8 and surrogateescaped invalid bytes so an undecodable line never collides with a
    literal U+FFFD name or vanishes from a report."""
    text = raw.decode("utf-8", "surrogateescape") if isinstance(raw, bytes) else raw
    found = [line for line in re.split(r"\r?\n", text) if line.strip()]
    return found if repeated else list(dict.fromkeys(found))


def names(path, repeated=False):
    """The tests a suite named in the file one of ak's variables names it (`AK_RAN` and its
    kin), one a line, each once and as written, since ak hands them back in `AK_ONLY`, or with
    `repeated` as often as it did; none where it wrote none there.  Read outside the box, a link could reach a file the box masked, a
    credential: a link names none."""
    if not path.is_file() or path.is_symlink():
        return []
    return parse_names(path.read_bytes(), repeated)


def recovered_session(out_dir):
    """The conversation id a killed turn never wrote down, read back out of its own stream.

    Every adapter writes `session_id` after its CLI exits, by pulling the id out of the events
    the CLI streamed -- so a turn that was killed has the events and no file.  Without this the
    retry would open a fresh conversation and the killed turn's work would be gone.  The three
    shapes are Claude's `session_id`, Codex's `thread_id` and Muse's `stream.id`, besides a
    capitalized `sessionID` and a `conversation_id` other CLIs stream; the last one seen wins,
    as in claude.sh, and an id does not change within a turn anyway.
    """
    found = None
    try:
        with (Path(out_dir) / "events.jsonl").open(errors="replace") as fh:
            for line in fh:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                stream = event.get("stream")
                value = (event.get("session_id") or event.get("sessionID")
                         or event.get("thread_id") or event.get("conversation_id")
                         or (stream.get("id") if isinstance(stream, dict) else None))
                if isinstance(value, str) and value.strip():
                    found = value.strip()
    except OSError:
        return None
    return found


def shell_timeout_ms():
    """Let the harness accept long calls without promising an uninterrupted turn.

    This is the shell maximum, not a silence exemption: a foreground tool whose
    harness emits no events can still lose its turn to the silence watchdog.
    """
    return str(int(record.CEILING_HOURS * 3600 * 1000))


def call(cfg, model_name, body, workspace, out_dir, role="executor", session=None, env=None,
         limit=None, places=(), where=lambda _workspace: "", hidden=()):
    """Run one turn.  Returns (exit_code, final_text, session_id, killed); out_dir holds the
    artifacts.

    The turn is given config.seatless_env(): a worker is nobody's seat, so nothing it starts --
    a nested `ak run`, a smoke suite -- is launched from the seat the loop was launched from.

    A Claude turn is also given BASH_DEFAULT_TIMEOUT_MS and BASH_MAX_TIMEOUT_MS at the
    done-when ceiling so the harness default need not force a command into the background.
    This does not bypass the event-silence watchdog during a foreground tool call: the
    `[worker] heartbeats` a harness streams while a tool blocks are not activity. Codex
    and Muse expose no equivalent knob (their shell timeout is per tool call, chosen by the model),
    so their environment is unchanged.

    A turn whose event stream stays silent for `limit` seconds is killed with everything
    it spawned and comes back as TIMEOUT with `killed`. There is no total turn limit.

    A turn that cannot authenticate never becomes one of those silences.  The harness's `auth`
    verb is asked before the launch, and again where a turn was over within AUTH_GRACE having
    streamed nothing.  Its own logout words in the turn's diagnostics say it too, whatever the
    turn's exit code -- and they are watched for while the turn is still running, so a harness
    that said it and then hung, or that said it and kept emitting events, is stopped on the
    line it already wrote rather than on a window that never closes.  Either way `LoginExpired`
    is raised at once: waiting out twenty minutes and spending three retries on a wall is how
    one expired token turned into three dead runs and an hour apiece.

    The gate carries REAL_USERS when `users_declared` says `real` at the commit `env` names
    under BASE_ENV, read by the loop's own reader on every turn that has the gate: a reviewer's first turn, its retries, and
    a follow-up that starts a new conversation all hold it.  No other preamble has the gate.

    `places` are directories the turn may write beside its workspace, out dir and harness state;
    `hidden` are files and folders its box shows empty.
    `where(workspace)` gives the line that opens the prompt, read as the prompt is written:
    the checkout can move until then, during the login check and between attempts alike.
    """
    from . import gitcall, launch_memory, machine_turn
    from .harness import load as harness_plugin
    effort_role = "reviewer" if role.startswith("reviewer") else "executor"
    entry = config.launch_model(cfg, model_name, effort_role)
    effort = config.role_effort(entry, effort_role)
    adapter = config.adapter(entry["harness"])
    extra = {}
    if entry["harness"] == "claude":
        cap = shell_timeout_ms()
        extra = {"BASH_DEFAULT_TIMEOUT_MS": cap, "BASH_MAX_TIMEOUT_MS": cap}
    turn_env = {**config.seatless_env(), **extra, **(env or {}), "AK_RUN_CODE": str(config.REPO)}
    gitcall.integration_env(turn_env)
    if role in ("reviewer", "reviewer-pr"):
        # Drop inherited checkout/config-file selectors so git uses the private copy and nested subprojects.
        for key in (*gitcall.WORKTREE_ENV, "GIT_CONFIG"):
            turn_env.pop(key, None)
    ok, why = auth_ok(entry["harness"], run_id=turn_env.get(RUN_MARKER),
                      account=turn_env.get(config.ACCOUNT_ENV), provider=entry["provider"])
    if ok is False:
        raise LoginExpired(entry["harness"], why)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Authentication can refuse before launch; only a started call needs a pending record.
    (out_dir / "pending").touch()
    (out_dir / "harness").write_text(entry["harness"])
    # the login history keeps its tokens under, and the model they were spent on for a harness
    # whose events name none; read by nothing that reads the turn's words
    (out_dir / "account").write_text(turn_env.get(config.ACCOUNT_ENV) or config.DEFAULT_ACCOUNT)
    (out_dir / "model").write_text(entry["model"])
    checks = json.loads(turn_env.pop(hand_in.CHECKS_ENV, "null"))
    base = turn_env.pop(BASE_ENV, None)
    preamble = PREAMBLES[role]
    if hand_in.owner_check(role, (checks or {}).get("shared_quote_dir")):
        preamble = "You are the reviewer checking the owner's requests. Read the record without editing it."
    elif (checks or {}).get("asks") is not None:
        preamble = "You are the reviewer listing what the owner asked for. Write asks.md without editing the record."
    elif GATE in preamble:
        users_env = gitcall._worktree_env(workspace) if role in ("reviewer", "reviewer-pr") else None
        if users_declared(workspace, base, env=users_env) == "real":
            preamble = preamble.replace(GATE, f"{GATE}\n{REAL_USERS}")
            if role in ("reviewer", "reviewer-pr"):
                checks = {**(checks or {}), "real_users": True}
    turn_env[hand_in.ENV] = hand_in.start(out_dir, workspace, turn_env.pop(hand_in.CONTINUE, None),
                                        role=role, findings=turn_env.pop(hand_in.FINDINGS_ENV, None),
                                        checks=checks)
    prompt = out_dir / "prompt.md"
    line = where(workspace)
    prompt.write_text(f"{preamble}\n\n{line}\n\n{body}" if line else f"{preamble}\n\n{body}", encoding="utf-8")
    cmd = [str(adapter), "run", entry["model"], effort, str(workspace), str(prompt), str(out_dir)]
    if session:
        cmd.append(session)
    began = time.monotonic()
    # the same scan the turn is judged by afterwards, handed to the watchdog so a harness
    # that says it is logged out and then hangs -- or keeps emitting events, which resets
    # the silence window for ever -- is stopped on the line it already wrote
    watching = auth_scanner(entry["harness"])
    # The adapter's own stderr, which is not the harness's: a line it prints before it hands
    # the harness `2>"$out/stderr.log"` -- `opencode.sh: opencode is not installed` -- went to
    # the loop's stderr and never reached the turn's diagnostics.  It is kept apart while the
    # harness writes that file, and added to the end of it once the turn is over.
    own = out_dir / "adapter-stderr.log"
    paths = config.manifest(entry["harness"]).get("worker", {})
    watch = {"silence": limit, "activity": out_dir / "events.jsonl",
             "heartbeats": paths.get("heartbeats", ()), "abort": lambda: watching(out_dir)}
    run = gitcall.run_child_env().get(RUN_MARKER, "")
    run_dir = run if os.path.isdir(run) else None

    def launch(argv, *, machine=None, **kwargs):
        launch_memory.launch(run_dir, effort_role if machine is None else None)
        if run_dir and machine is not None:
            from . import history     # here, not at the top: history imports gitcall, which imports worker
            history.note_turn_machine(run_dir, out_dir, machine)
        return limited(argv, None, **watch, **kwargs)
    # only the box here can hide what the workspace holds
    away = not hidden and machine_turn.call(entry, cmd, workspace, out_dir, turn_env, places,
                                            session, launch)
    if away:
        code, killed, session = away
    else:
        hidden = [*hidden, *config.unswitched_files(entry["harness"], turn_env),
                  *config.manifest_paths(paths.get("tools", ()), turn_env)]
        if run_dir:
            from . import history
            # Record before building the box so bwrap mounts the receipt folder empty and
            # read-only even when a `--no-worktree` checkout is HOME itself.
            if folder := history.note_turn_machine(run_dir, out_dir):
                hidden.append(folder)
        if token := config.worker_token(entry["harness"], turn_env.get(config.ACCOUNT_ENV)):
            token = Path(workspace, turn_env.get("HOME") or Path.home(), ".agentkit", config.PLACES["SECRETS"], token)
        with box.command(cmd, turn_env, out_dir, cwd=workspace,
                         state=paths.get("state", ()), places=places,
                         logins=paths.get("logins", ()),
                         hidden=hidden, token=token) as (cmd, turn_env, spawn), \
                own.open("wb") as err:
            code, _, killed = launch(cmd, env=turn_env, stderr=err, **spawn)
        if not killed:
            code = box.returncode(out_dir, code)
    harness_plugin(entry["harness"]).record_turn(out_dir, config.STATE,
                                                turn_env.get(config.ACCOUNT_ENV, ""))
    try:
        said = own.read_bytes()
        own.unlink()
        if said:
            with (out_dir / "stderr.log").open("ab") as fh:
                fh.write(said)
    except OSError:
        pass
    final = out_dir / "final.md"
    text = final.read_text(errors="replace") if final.exists() else ""
    if not away:    # a machine's turn says which conversation it leaves
        sid_file = out_dir / "session_id"
        sid = sid_file.read_text(errors="replace").strip() if sid_file.exists() else ""
        session = sid or recovered_session(out_dir)
    mark = watching(out_dir)
    if not mark and not killed and said_nothing(out_dir) \
            and time.monotonic() - began < AUTH_GRACE:
        # nothing streamed and it was over in a minute: this turn never reached the model, so
        # ask why before treating a silence as one -- the verb, not a guess at the stderr
        authed, said = auth_ok(entry["harness"], run_id=turn_env.get(RUN_MARKER),
                               account=turn_env.get(config.ACCOUNT_ENV),
                               provider=entry["provider"])
        mark = said if authed is False else None
    if mark:
        raise LoginExpired(entry["harness"], mark, session)
    return code, text, session, killed


def turn(cfg, model_name, body, workspace, out_dir, role="executor", session=None, env=None,
         limit=None, log=None, places=(), where=lambda _workspace: "", hidden=()):
    """One call and its cleanup; the fifth result says whether it left processes running."""
    # Let call apply harness defaults over inheritance; pass only explicit overrides.
    env = dict(env or {})
    # A turn ends independently of the suite and the loop's helpers, even on a plain host.
    marker = env.get(RUN_MARKER) or os.environ.get(RUN_MARKER) or run_marker("worker")
    marker = f"{marker}/turn-{uuid.uuid4().hex}"
    env[RUN_MARKER] = marker
    log = log or (lambda message: print(message, file=sys.stderr))
    try:
        result = call(cfg, model_name, body, workspace, out_dir, role, session, env=env,
                      limit=limit, places=places, where=where, hidden=hidden)
    finally:
        left = box.leftovers(out_dir)
        for pid, command in left:
            log(f"{role} {model_name} left process {pid}: {command}; stopping it")
        # Auth probes are helpers outside the turn's box; the marker still guards them.
        probes = marked_pids(marker, exact=True)
        for pid in probes:
            try:
                command = (Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
                           .replace("\0", " ").strip())
            except OSError:
                command = "command unavailable"
            log(f"{role} {model_name} left process {pid}: {command}; stopping it")
        if probes:
            kill_marked(marker, log=log, exact=True)
    return (*result, bool(left or probes))


def main(argv):
    if command_help.show("worker", argv):
        return 0
    opts = {"--workspace": None, "--out": None, "--session": None, "--role": "executor"}
    positional = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in opts:
            if i + 1 >= len(argv):
                raise config.Error(f"{arg} needs a value")
            opts[arg], i = argv[i + 1], i + 2
        elif arg.startswith("-"):
            raise config.Error(f"unknown flag {arg!r}; {command_help.WORKER_USAGE}")
        else:
            positional.append(arg)
            i += 1
    if len(positional) != 2:
        raise config.Error(command_help.WORKER_USAGE)
    model_name, task_path = positional
    if opts["--role"] not in PREAMBLES:
        raise config.Error(f"--role must be one of {', '.join(PREAMBLES)} (got {opts['--role']!r})")
    task = Path(task_path).expanduser()
    if not task.is_file():
        raise config.Error(f"no such task file: {task}")
    workspace = Path(opts["--workspace"] or ".").expanduser().resolve()
    if not workspace.is_dir():
        raise config.Error(f"no such workspace: {workspace}")
    cfg = config.load()
    config.ensure_dirs()
    out = Path(opts["--out"]).expanduser() if opts["--out"] else config.TMP / f"worker-{model_name}-{task.stem}"
    try:
        code, _, _, _, _ = turn(cfg, model_name, task.read_text(), workspace, out, opts["--role"],
                                opts["--session"])
    except LoginExpired as expired:
        # one turn on its own has no run to park: say what is wrong and what fixes it
        raise config.Error(str(expired)) from None
    print(Path(out) / "final.md")
    if code != 0:
        print(f"ak worker: {model_name} exited {code}; see {Path(out) / 'stderr.log'}", file=sys.stderr)
    return code
