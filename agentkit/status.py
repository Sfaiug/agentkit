"""`ak run status`: the run table, one run's details, and the words they use."""

import json
import math
import os
import re
import stat
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from . import (behind, check_activity, config, gate, gc, gitcall, handback, history, host, look, orch, parsed,
               scoreboard, staffing, stop, transitions)
from . import job as jobs
from . import land as landing
from . import record as run_record
from . import task as taskfile


def parked_line(state, run_id=None, now=None, *, activity=None):
    """The dim note under a parked run's status row.

    Reuse the row's activity so the note agrees with it throughout the draw.
    Usage windows and stalls already have their own lines.
    """
    name = run_id or state.get("run_id") or "?"
    if transitions.landing_line(state):
        return (activity[1] if activity is not None
                else _landing_activity(None, state, now, run_id=run_id)[1])
    word = state.get("state")
    if word in ("error", "waiting"):
        return (activity if transitions.may_be_going(state) and activity is not None
                else _retry_activity(state, name, now))[1]
    if word == "exhausted" and transitions.exhausted_wait(state) == "reviewer":
        return "exhausted · resumes when a reviewer is eligible"
    return ""


def _retry_activity(state, name, now, index=None):
    """The row and its note share one admission, even if the seat closes during the draw."""
    from . import menu
    now = time.time() if now is None else now
    error = state.get("state") == "error"
    admission = transitions.tick_admission(state, now=now) if transitions.may_be_going(state) else ""
    if not admission:
        reason = handback.handback_reason(state)
        settled = transitions.settled(state, index)
        if error and settled:
            return "done", f"error: {reason}"
        word = "needs you" if error or (not settled and transitions.needs_recovery(state)) else "done"
        return word, f"run {name} parked: {reason}"
    if error:
        at = state["error_retry_at"]
        try:
            when = "due" if at <= now else time.strftime("%H:%M", time.localtime(at))
        except (OverflowError, OSError, ValueError):
            when = "due"
        note = f"error · retry {when}"
    else:
        wait = state.get("waiting_on")
        ref = run_record.text(wait, "ref") if isinstance(wait, dict) else None
        note = f"waiting · retry after the next merge to {ref or transitions.conflict_upstream(state)}"
    task = menu.Task(menu.task_stage(state), "waiting", name, since=state.get("finished_at"), now=now)
    age = f" · waiting {task.age}" if task.age else ""
    return "waiting", f"{note} · {admission}{age}"


def executor_line(state):
    """Who executed: `astra \u2192 opus (ran dry)` where the work changed hands mid-run.

    The arrow reads in the order the models held the work, and the reason in brackets is why
    the last one before the current model stopped -- never a guess, always what run.json says.
    The tick's entries name the move without the model half, so a link reads `from` where
    `model` is missing and the brackets read `reason` where `why` is.
    """
    name = str(state.get("executor", "?"))
    history = [entry for entry in state.get("executor_history") or [] if isinstance(entry, dict)]
    # a handover attempt that went nowhere (an older record, the tick's) is no link and no reason
    held = [e for e in history
            if e.get("from") is None or e.get("to") is None or e["from"] != e["to"]]
    if not held:
        return name
    chain = " \u2192 ".join([*(str(e.get("model") or e.get("from") or "?") for e in held), name])
    return f"{chain} ({held[-1].get('why') or held[-1].get('reason') or 'changed'})"


def blocked_note(state, word=None):
    """`! blocked \u00b7 <why>` for a run the orchestrator has to write a new task for, else "".

    The one dim line `ak run status` keeps under a blocked row: the glyph
    and the word for what it is, then why.  A blocked run is final -- `ak run resume` refuses
    it -- so the line says what happened and never offers a number to resume from.  `word`
    is the row's own, where the row's word is the listing's (`status_state_word`).
    """
    if state.get("state") != "blocked":
        return ""
    from . import menu, terminal
    why = " ".join((state.get("error") or "the task cannot be completed as written").split())
    return f"{terminal.state_glyph(word or menu.run_state_word(state))} blocked \u00b7 {why}"


def handback_waiting(state):
    """`hand-back waiting: <why>` for an ending held for a closed seat, else "".

    The one line `ak run status` keeps under a row whose seat the owner closed or ak could not
    reopen: the ending was never typed, so the wait has to be visible somewhere.  A seat
    mid-turn leaves the same flag without a reason, and shows no line: the tick types it at the
    next quiet prompt.
    """
    if not handback.undelivered(state):
        return ""
    why = state.get("handback_wait_reason")
    if not why:
        return ""
    return f"hand-back waiting: {why}"


def job_handback_waiting(job):
    """The line under a job whose result still waits for its seat, else "".

    Unlike a run's (`handback_waiting`), it shows without a reason too: a seat can be in a turn
    for hours, and nothing else under the job says its result was not handed over.
    """
    return (handback_waiting(jobs.saying_why(job)) or "hand-back waiting") if job.get("handback_pending") else ""


def job_row(directory, job):
    """A job as `--json` prints it: its receipt, why its result waits, and where that and its log are."""
    return {**jobs.saying_why(job), "paths": {"record": str(jobs.receipt_path(directory)),
                                               "logs": str(directory / "log.txt")}}


def run_scope_dir(scope):
    """This run's scope directory under the runs slice, or None where there is none.

    A scope the manager never made -- a plain start, or one already collected --
    has no directory, and says nothing: the marker scan below is the fallback.
    """
    if not isinstance(scope, str) or not scope or scope == "none" or scope.startswith("none ("):
        return None
    try:
        runs_dir = orch.slice_cgroup() / orch.run_slice_name()
    except (OSError, ValueError):
        return None
    for suffix in (".scope", ".service"):
        name = scope if scope.endswith(suffix) else f"{scope}{suffix}"
        candidate = runs_dir / name
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return None


def scope_alive(state, scope_dir=None, _marker=None, _rss=None, _active=None):
    """(live processes, resident bytes) for an unfinished run, or None.

    The scope's cgroup answers first, where the run has one; without systemd
    the marker scan counts what still carries the run's name, plus the loop
    itself while it is still the run's own.  A finished run owns nothing and
    says nothing.  Anything unreadable fails open to no reading, the way every
    gate here does: no cgroup, no answer, no line.
    """
    if (state or {}).get("state") in run_record.ENDED:
        return None
    if scope_dir is None and (state or {}).get("scope"):
        scope_dir = run_scope_dir(state.get("scope"))
    if scope_dir is not None:
        readings = host._scope_readings(scope_dir)
        if readings is not None:
            return readings
    run_id = (state or {}).get("run_id")
    marker = _marker or stop.marker_pids
    try:
        pids = list(marker(run_id)) if run_id else []
    except (OSError, ValueError, TypeError):
        return None
    active = _active or run_record.process_active
    try:
        loop_alive = bool(active(state))
    except (OSError, ValueError, TypeError, AttributeError):
        loop_alive = False
    pid = (state or {}).get("pid")
    if loop_alive and isinstance(pid, int) and pid > 0 and pid not in pids:
        pids.append(pid)
    rss = _rss or host.resident_bytes
    total = 0
    for member in pids:
        try:
            reading = rss(member)
        except (OSError, ValueError, TypeError):
            reading = None
        if reading is not None:
            total += reading
    if not pids:
        # Without /proc there is no scan to believe: a host that cannot answer
        # shows no line rather than a zero.
        try:
            if not Path("/proc").is_dir():
                return None
        except OSError:
            return None
    return len(pids), total


def format_alive_memory(mem_bytes):
    """Resident bytes the way the host line says gigabytes: `1.2 GB`, `50 MB`."""
    try:
        mb = float(mem_bytes) / (1024 * 1024)
    except (TypeError, ValueError):
        return "? MB"
    if mb >= 1024:
        return f"{host._g(mb)} GB"
    if mb >= 1:
        return f"{mb:.0f} MB"
    kb = mb * 1024
    return f"{kb:.0f} KB" if kb >= 1 else "0 KB"


def format_alive(count, mem_bytes):
    """`3 processes · 1.2 GB`: live processes and their resident memory, one line."""
    word = "processes" if count != 1 else "process"
    return f"{count} {word} · {format_alive_memory(mem_bytes)}"


def alive_line(state, scope_dir=None, _marker=None, _rss=None, _active=None):
    """`3 processes · 1.2 GB` under an unfinished run's row, else "".

    The one dim line that says what is still alive under the run: the scope's
    cgroup count and resident memory, or the marker scan's where there is no
    scope.  A finished run shows neither count nor memory.
    """
    readings = scope_alive(state, scope_dir, _marker, _rss, _active)
    if readings is None:
        return ""
    count, mem_bytes = readings
    return format_alive(count, mem_bytes)


def stop_note(state):
    """`stopped · <why>` for a run a cap or a kill ended, `× FAIL` for one its review failed,
    else "".

    The one dim line a stopped or failed run keeps under its row: what ended it, in the
    run's own words.  A run the memory cap killed says its ceiling here too,
    so a `fail` on `killed: memory cap 4 GB` never reads as work that was judged.
    """
    if (state or {}).get("state") == "stopped":
        why = " ".join((state.get("error") or "stopped by the user").split())
        return f"stopped · {why}"
    err = " ".join(((state or {}).get("error") or "").split())
    lowered = err.lower()
    if "killed" in lowered or "memory cap" in lowered:
        return err
    if (state or {}).get("state") == "fail" and state.get("verdict") == "FAIL":
        from . import terminal
        return terminal.state_label("FAIL")
    return ""


def status_word(state, cfg=None):
    """What `ak run status` says became of a finished run's work.

    `delivery` already knows: this is that answer with the verdict taken off, because the
    status line carries the verdict in a column of its own.  So a run with no repository reads
    `delivered`, and `merged` and `not merged: <reason>` stay what they always were -- a
    repository run's answer, about a branch a run without one never had.  A merged run is
    `merged` whatever today's config makes of its review's providers: the merge happened.
    """
    if not state.get("finished_at"):
        return ""
    if state.get("merged"):
        return "merged"
    if state.get("pr"):
        return "PR open"
    word = transitions.delivery(state, transitions.report_config(cfg))
    return word[len("PASS, "):] if word.startswith("PASS, ") else ""


def step_word(state):
    """The step a live run is in and how long it has been there: `executor 41m`, `merge 1m`.

    Only a running run has one.  A finished run's step is over, and what became of its work is
    the column that says something.
    """
    if state.get("state") != "running" or not state.get("step"):
        return ""
    at = state.get("step_at")
    if type(at) not in (int, float):
        return str(state["step"])
    return f"{state['step']} {orch.span(time.time() - at)}"


def _date(at, machine=False):
    if machine:
        # JSON has always filtered and sorted missing dates as zero and booleans as numbers.
        at = at or 0
        if isinstance(at, float) and math.isnan(at):
            return None
        return at if isinstance(at, (int, float)) else None
    return at if run_record.finite_number(at) else None


def _run_date(state, machine=False):
    return _date(state.get("finished_at") or state.get("started_at"), machine)


def actionable(state):
    if state.get("recovery_acknowledged_at"):
        return False
    recent_failure = (state.get("state") in run_record.FAILED
                      and (finished := _run_date(state)) is not None
                      and time.time() - gc.GC_AGE < finished <= time.time())
    pending_delivery = (state.get("state") == "pass" and state.get("repo")
                        and not state.get("merged") and not state.get("no_merge")
                        and not state.get("on_target")
                        and not state.get("review_pr") and not state.get("review_posted"))
    return bool(transitions.unfinished(state) or recent_failure or pending_delivery)


def status_key(pair, machine=False):
    state = pair[1]
    return (state.get("state") in run_record.ACTIVE, bool(actionable(state)),
            _date(state.get("interrupted_at"), machine) or _run_date(state, machine) or 0)


def result_paths(directory, state):
    return {"result": str(directory / "result.md"), "record": str(directory / "run.json"),
            "logs": str(directory), "workspace": state.get("worktree"),
            "workspace_present": bool(state.get("worktree") and Path(state["worktree"]).exists())}


def workspace_location(state, present):
    """`present`, or what a missing checkout still leaves behind.

    Every other cleanup keeps the local branch, so `removed; branch/PR retained`
    is the whole story -- except the exits `record.branch_gone` names, which say
    `removed; branch removed` instead.
    """
    if present:
        return "present"
    if run_record.branch_gone(state):
        return "removed; branch removed"
    return "removed; branch/PR retained"


def resume_age(state, now=None):
    """`resumed 13:05 · continued the executor's turn` for an hour after a resume, else "".

    Printed as a note under the row while the resume is still the news, leaving the
    row's age column to the run's total age. `turn restarted` is a session the harness
    could not continue, so the role went on in a fresh conversation.

    Only a model turn is a turn: a slot wait, the done-when gate and the merge are steps
    the loop continues itself, and the line names them as what they are.
    """
    note = state.get("resume_notice")
    if not isinstance(note, dict):
        return ""
    at = note.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return ""
    now = time.time() if now is None else now
    if not 0 <= now - at <= transitions.RESUME_VISIBLE:
        return ""
    clock = time.strftime("%H:%M", time.localtime(at))
    if note.get("restarted"):
        return f"resumed {clock} · turn restarted"
    role = note.get("role") or "executor"
    what = f"the {role}'s turn" if role in transitions.TURN_ROLES else f"the {role}"
    return f"resumed {clock} · continued {what}"


def death_lines(state):
    """One line per recorded ending of a loop, for `ak run status <id>`: a death, or the host's
    restart (`transitions.restart_ended`)."""
    lines = []
    deaths = state.get("deaths")
    for death in deaths if isinstance(deaths, list) else ():
        if not isinstance(death, dict):
            continue
        when = death.get("at")
        if isinstance(when, (int, float)) and not isinstance(when, bool):
            clock = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))
        else:
            clock = "?"
        reason = death.get("reason") or ""
        parked = " parked" if death.get("parked") else ""
        ended = "host restart" if death.get("restart") else "death"
        lines.append(f"  {ended} {clock} pid {death.get('pid')}{parked}: {reason}")
    return lines


STATUS_HEADERS = ["id", "title", "state", "worker", "round", "age"]


def _safe_run_dir(candidate):
    """Return `candidate` if it is a direct non-symlink child directory of config.RUNS, else None."""
    try:
        path = Path(candidate)
        runs = config.RUNS.resolve()
        if (not path.name or path.name.startswith(".")
                or path.parent not in (config.RUNS, runs) or path.is_symlink()):
            return None
        if path.resolve().parent != runs:
            return None
        if path.exists() and not path.is_dir():
            return None
    except (OSError, TypeError, ValueError):
        return None
    return path


def _run_dir(name):
    """A direct non-symlink run directory under config.RUNS, or None if untrusted."""
    if (not isinstance(name, str) or not name or name.startswith(".")
            or any(ch in name for ch in ("/", "\\", "\0"))):
        return None
    return _safe_run_dir(config.RUNS / name)


def _listed_record(directory):
    # A lander on another seat can replace even an ended record before the first
    # position. Only lend the listing's read while the file still has its stamp.
    stamp = parsed._restat(directory / "run.json")
    state = run_record.read_state(directory)
    if stamp is not None and state is not None:
        look.keep((_listed_record, directory, stamp), state if run_record.not_ended(state) else None)
    return state


def _landing_record(directory, saved, found, *, ended=False):
    # Pin the folder even when we can only search it. A link or pipe can replace either
    # entry between listing the runs and opening a record.
    with ExitStack() as held:
        try:
            flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
            folder = os.open(directory, flags)
            held.callback(os.close, folder)
            info = os.stat("run.json", dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            return saved  # A run collected since the snapshot still belongs to it.
        if not stat.S_ISREG(info.st_mode):
            return None
        if saved is not ...:
            return saved
        listed = (_listed_record, directory, parsed._stamp(info))
        if listed in found:
            if found[listed] is not None or not ended:
                return found[listed]
            # An ended dependency's finish can date a wait. The listing already read it.
            if (key := run_record._seen(directory)) in found:
                return found[key]

        def opener(_, flags):
            return os.open("run.json", flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)

        def read(path):
            nonlocal opened
            with open(path, opener=opener) as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    return None, None, False
                opened = True
                return parsed.measure(source.fileno, lambda: run_record._parsed_or_none(source.read()))

        path, opened = directory / "run.json", False
        state = parsed.read(path, run_record._state, from_open=read,
                            select=None if ended else (run_record._named, run_record.not_ended))
        if state is not None and not opened:
            # parsed's path stat follows links. Accept a hit only for the regular file we saw.
            kept = parsed.kept(path, run_record._state)
            if not kept or kept[0] != parsed._stamp(info) or kept[1] is not state:
                return None
        return state


def _valid_line(line):
    return (isinstance(line, str) and bool(line) and line not in (".", "..")
            and not any(ch in line for ch in ("/", "\\", "\0")))


def _safe_landing_record(state):
    # Priority also consults runs outside this line, including runs with no wait at all.
    if not isinstance(state, dict) or not run_record.not_ended(state):
        return False, False
    if (repo := state.get("repo")) is not None and (not isinstance(repo, str) or "\0" in repo):
        return False, False
    if "\0" in (transitions.launched_name(state) or ""):
        return False, False
    wait = state.get("waiting_on")
    if isinstance(wait, dict):
        if "line" in wait and not isinstance(wait["line"], str):
            return False, False
        if landing.green_delivery(wait):
            after = wait.get("after", {})
            if (not isinstance(wait["land"], str) or not isinstance(after, dict)
                    or not all(isinstance(tree, str) for tree in after.values())):
                return False, False
            # A continuing delivery can have a damaged process or worktree receipt.
            return True, landing.member(state)
        if not run_record.finite_number(state.get("landing_reds", 0)):
            return False, False
        if state.get("state") == "waiting" and "line" in wait:
            return True, landing.member(state)
    return True, False


@check_activity._optional()
def _read_peer(name):
    if not (directory := _run_dir(name)):
        return
    found = getattr(look._FOUND, "by", {})
    snapshot = found.get(("landing records", config.RUNS))
    if snapshot:
        # Another row already froze the line, including continuing deliveries.
        state = next((s for d, s in snapshot[0]["runs"] if d == directory), None)
    if not snapshot or state is None:
        saved = found.get(("task record", directory), ...)
        if "runs" in found:
            saved = look.once(("task records", config.RUNS), lambda: dict(found["runs"])).get(directory)
        state = _landing_record(directory, saved, found, ended=True)
        # The ordinal omits ended records. Only borrow their finish times.
        if snapshot and isinstance(state, dict) and run_record.not_ended(state):
            return
    if not isinstance(state, dict):
        return
    if not run_record.not_ended(state):
        return state, False
    safe, member = _safe_landing_record(state)
    if safe:
        return state, member


def _peer(name):
    peer = look.once((_peer, config.RUNS, name), lambda: _read_peer(name))
    return peer if peer and peer[0].get("run_id", name) == name else ({}, False)


def _green_peers(line, peers):
    for name, (state, member) in peers.items():
        if member and (wait := state["waiting_on"])["line"] == line and landing.green_delivery(wait):
            yield name, state


def dependencies(wait, run):
    """Read through one more hop for land.line's counts and deliver_next's exclusions.
    Even when identical trees point at each other, each rank needs only direct prerequisites.
    """
    peers = {name: _peer(name) for name in wait["after"] if name != run}
    if landing.green_delivery(wait):
        for _, other in list(_green_peers(wait["line"], peers)):
            for name in other["waiting_on"].get("after", {}):
                if name != run and name not in peers:
                    peers[name] = _peer(name)
    return peers


def blockers(state, run, peers, order):
    """The names in after that would hold this verdict at the lander's next wake."""
    wait = state["waiting_on"]
    line, after = wait["line"], wait["after"]
    if landing.red_stack(wait):
        return {name for name, (other, member) in peers.items()
                if member and other["waiting_on"]["line"] == line}

    records = [(config.RUNS / name, other) for name, (other, _) in peers.items() if other]
    with look.aside(), look.one_look({"runs": records}):
        anew = landing.landing_anew()
    green = dict(_green_peers(line, peers))
    if order is None and green and _safe_landing_record(state)[1]:
        # Only deliveries: sorting unchecked members would ask Git about priority.
        deliveries = [(config.RUNS / name, dict(other, state="waiting")) for name, other in green.items()]
        deliveries.append((config.RUNS / run, state))
        with look.aside(), look.one_look({"runs": deliveries}):
            order = [d.name for d, _ in landing.line(config.RUNS / line)]
    held = anew.intersection(after)
    if order and run in order:
        for name in order[:order.index(run)]:
            if name in after and name in green and anew.isdisjoint(green[name]["waiting_on"].get("after", ())):
                held.add(name)
    return held


def _landing_view():
    """A private look and per-line membership index for land.line, leaving outer snapshots intact."""
    found = getattr(look._FOUND, "by", {})
    root = config.RUNS
    try:
        roots = root, root.resolve()
        if "runs" in found:
            rows = found["runs"]
        else:
            run_record._prime_named()
            rows = ((root / name, ...) for name in sorted(os.listdir(root)))
    except FileNotFoundError:
        rows = ()
    except OSError:
        return None
    records, lines = [], {}
    for row in rows:
        try:
            candidate, saved = row
            if saved is not ... and (not isinstance(saved, dict) or not run_record.not_ended(saved)):
                continue
            directory = Path(candidate)
            if not directory.name or directory.name.startswith(".") or directory.parent not in roots:
                continue
            if (_peer, root, directory.name) in found:
                state, is_member = _peer(directory.name)
                if not state or not run_record.not_ended(state):
                    continue
            else:
                state = _landing_record(directory, saved, found)
                safe, is_member = _safe_landing_record(state)
                if not safe:
                    continue
            # Freeze continuing-delivery membership for the pass so green and full lookups agree
            # without re-polling live processes or worktrees mid-draw.
            if is_member:
                frozen = {**state, "state": "waiting"} if state.get("state") != "waiting" else state
                wait = frozen["waiting_on"]
                greens, others = lines.setdefault(wait["line"], ([], set()))
                if landing.green_delivery(wait):
                    greens.append((directory, frozen))
                else:
                    others.add(directory.name)
            elif isinstance(wait := state.get("waiting_on"), dict) and landing.green_delivery(wait):
                frozen = {k: v for k, v in state.items() if k != "waiting_on"}
            else:
                frozen = state
            # Only the sort sees a continuing delivery as parked. landing_anew needs its real step and state.
            if frozen is not state and _valid_line(directory.name):
                look.keep((_peer, root, directory.name), (state, is_member))
            records.append((directory, frozen))
        except (run_record.StopRequested, gitcall.Stopped):
            raise
        except Exception:
            continue  # One unreadable sibling cannot hide the rest of the line.
    return {**found, "runs": records}, lines


def _landing_order(line, name, requested=None):
    """(ordered_names, total_members) for `line`, or None when unavailable.

    Green positions depend only on green deliveries, and a member that just left needs only the
    remaining count. Sort unchecked members (and query Git for priority) only when a requested
    name is currently non-green in the post-refresh snapshot.
    """
    if not _valid_line(line):
        return None
    if (snapshot := look.once(("landing records", config.RUNS), _landing_view)) is None:
        return None
    view, lines = snapshot
    found = getattr(look._FOUND, "by", None)
    full_key = ("landing line", config.RUNS, line)
    if isinstance(found, dict) and full_key in found:
        return found[full_key]
    greens, others = lines.get(line, ([], set()))
    need_full = bool(others & (requested if requested is not None else {name}))
    key = full_key if need_full else ("landing green", config.RUNS, line)

    def compute():
        pool_view = view if need_full else {**view, "runs": greens}
        try:
            with look.aside(), look.one_look(pool_view):
                ahead = [directory.name for directory, _ in landing.line(config.RUNS / line)]
        except (run_record.StopRequested, gitcall.Stopped):
            raise
        except Exception as exc:
            if isinstance(exc, OSError) and not need_full:
                look.keep(full_key, None)
            return None
        return ahead, len(ahead) if need_full else len(ahead) + len(others)

    return look.once(key, compute)


def _landing_ordinal(state, name, line, requested=None, *, order=...):
    if order is ...:
        order = _landing_order(line, name, requested)
    if order is None:
        return ""
    ahead, total = order
    place = ahead.index(name) + 1 if name in ahead else total + 1
    suffix = ("th" if 10 <= place % 100 <= 20 else
              {1: "st", 2: "nd", 3: "rd"}.get(place % 10, "th"))
    target = (run_record.text(state, "target") or run_record.text(state, "base") or "main").removeprefix("origin/")
    return f"{place}{suffix} in line to land on {target}"


def _project_landing(directory, state, now=None, run_id=None, *, need_ordinal=True, checks=None):
    """Project a landing row once: return (word, note, None) when settled, else (None, note, (name, line))."""
    line = transitions.landing_line(state)
    raw_name = (run_id if run_id is not None else
                Path(directory).name if isinstance(directory, (str, os.PathLike)) else
                getattr(directory, "name", None) or state.get("run_id"))
    if not raw_name:
        raw_name = state.get("run_id")
    name = raw_name if isinstance(raw_name, str) and raw_name else "?"
    wait = state["waiting_on"]
    if need_ordinal and isinstance(wait.get("after"), dict) and wait["after"]:
        # Wait for the listing's one sort, including any unchecked rows requesting a place.
        with check_activity._optional():
            if (_valid_line(line) and landing.green_delivery(wait)
                    and landing.member(state) and not state.get("on_target")):
                return None, dependencies(wait, name), (name, line)
    run_dir = (_safe_run_dir(directory) if isinstance(directory, (str, os.PathLike))
               else _run_dir(raw_name))
    activity, reason, age = _projection(run_dir, state, now, checks)
    if activity == "moving":
        note = " ".join(part for part in (reason, age) if part)
        return "working", "" if note == "working" else note, None
    if activity == "spent":
        return "out of usage", " ".join(part for part in (reason or "out of usage", age) if part), None
    note = ""
    if activity == "waiting" and reason not in ("", "waiting", "waiting to land"):
        note = " ".join(part for part in (reason, age) if part)
    if not need_ordinal or (note and not landing.green_delivery(state["waiting_on"])):
        return "waiting", note, None
    return None, note, (name, line)


def _finish_landing(state, now, note, name, line, requested=None):
    from . import terminal
    try:
        order = _landing_order(line, name, requested)
        ordinal = terminal.plain(_landing_ordinal(state, name, line, order=order))
    except (run_record.StopRequested, gitcall.Stopped):
        raise
    except Exception:
        ordinal, order = "", None
    if isinstance(note, dict):
        from . import menu
        peers, note = note, ""
        with check_activity._optional():
            task = menu.verdict_task(state, name, now, peers, order[0] if order else None)
            note = " ".join(filter(None, (task.reason, task.age)))
    if ordinal:
        return "waiting", f"{note or 'waiting'} · {ordinal}"
    return "waiting", note or transitions.tick_admission(state, now=now)


@look.one_look()
def _landing_activity(directory, state, now=None, run_id=None, *, need_ordinal=True):
    """(state word, activity note) for a landing-line member, projected once with its directory."""
    word, note, pending = _project_landing(directory, state, now, run_id, need_ordinal=need_ordinal)
    if pending is None:
        return word, note
    return _finish_landing(state, now, note, *pending)


def _projection(directory, state, now, checks=None):
    from . import menu, terminal
    try:
        run_dir = directory if isinstance(directory, (str, os.PathLike)) else None
        projected = menu.task_projection(state, now=now, run_dir=run_dir, full_tests=True)
        if (not isinstance(projected, tuple) or len(projected) < 2
                or projected[1] not in ("moving", "waiting", "spent")):
            return None, "", ""
        reason = getattr(projected, "slot_note", None) or getattr(projected, "reason", None)
        age = getattr(projected, "age", None)
        reason = terminal.plain(reason).strip() if isinstance(reason, str) else ""
        age = terminal.plain(age).strip() if isinstance(age, str) else ""
        if until := getattr(projected, "hold_until", None):
            try:
                age += " · hold ends by " + time.strftime("%H:%M", time.localtime(until))
            except (OverflowError, OSError, ValueError):
                pass
        if checks is not None and getattr(projected, "machine", None):
            checks[directory] = projected
        return projected[1], reason, age
    except (run_record.StopRequested, gitcall.Stopped):
        raise
    except Exception:
        return None, "", ""


def _provider_wait(state, providers, cfg, now):
    """Return a live reason or an empty string so the caller keeps the recorded wait."""
    try:
        if providers is None:
            providers = look.once("status providers", staffing._cached_providers)
        return staffing.waiting(state, providers=providers, cfg=cfg, now=now)
    except run_record.StopRequested:
        raise
    except Exception:
        return ""


def _parked_activity(state):
    return (state.get("state") in ("error", "waiting")
            and (bool(transitions.landing_line(state)) or transitions.may_be_going(state)))


def _provider_wait_activity(state):
    return (state.get("state") == "waiting_login"
            or (state.get("state") == "exhausted" and transitions.exhausted_wait(state) == "window"))


def _has_post_merge_check(directory, state, now):
    """Whether a run outside active work can still have a post-merge suite or live check."""
    if not isinstance(directory, (str, os.PathLike)) or state.get("state") == "stopped":
        return False
    if behind.for_run(Path(directory).name, state):
        return True
    if not state.get("merged") or state.get("live_at") or not state.get("health"):
        return False
    from . import watch
    now = time.time() if now is None else now
    ended = state.get("finished_at")
    return run_record.finite_number(ended) and 0 <= now - ended <= watch.AFTER_MERGE_WINDOW


@look.one_look()
def _activity(directory, state, now=None, index=None, *, providers=None, cfg=None,
              summary=False, owed=False, need_note=True, checks=None):
    """(state word, activity note) for a worker or wait, read once for this draw."""
    from . import terminal
    kind = state.get("state")
    post_merge = False
    try:
        if _parked_activity(state):
            if transitions.landing_line(state):
                return _landing_activity(directory, state, now, need_ordinal=need_note)
            word, note = _retry_activity(state, directory.name, now, index)
            return word, terminal.plain(note)
        if kind not in run_record.ACTIVE and not _provider_wait_activity(state):
            post_merge = True
            # Skip history before asking the bar about a post-merge suite or live check.
            if not _has_post_merge_check(directory, state, now):
                return None
        activity, reason, age = _projection(directory, state, now, checks)
        duration = f" · {age}" if age else ""
        if not post_merge:
            if kind == "waiting_login":
                note = staffing.waiting_word(state) + duration
                return (note, "") if summary and not owed else ("waiting", note)
            if kind == "exhausted":
                if not summary:
                    reason = _provider_wait(state, providers, cfg, now) or reason
                return "out of usage", (reason or "exhausted") + duration
            if kind == "queued":
                if state.get("slot_waiting") is not False:
                    return "waiting", (reason or "waiting for a slot") + duration
                # A clock correction can put the release before the worker's recorded birth.
                if not age and (saved := run_record.text(state, "slot_wait_reason")):
                    return "waiting", terminal.plain(saved)
        if activity is None:
            return None if post_merge else ("unknown", "activity unavailable")
        word = "waiting" if activity == "waiting" else "working"
        if activity == "waiting" and reason == gate.GATE_WAIT:
            reason = gate.gate_turn_note(state) or reason
    except (run_record.StopRequested, gitcall.Stopped):
        raise
    except Exception:
        return None if post_merge else ("unknown", "activity unavailable")
    note = " ".join(part for part in (reason, age) if part)
    return word, "" if note == word else note


# A later run cannot change the status word for these states.
_NO_SUPERSESSION = (*run_record.ACTIVE, "pass", "stopped")


def _unsettled_attention(state, index=None):
    """Whether a run outside active or self-resuming work still waits for an owner decision."""
    kind = state.get("state")
    if kind in _NO_SUPERSESSION or _parked_activity(state) or _provider_wait_activity(state):
        return False
    if transitions.settled(state, index):
        return False
    return (transitions.needs_recovery(state) or kind in run_record.FAILED) and not transitions.going(state)


def status_state_word(state, index=None, owed=False, *, activity=None):
    """`ak run status`'s word for a run: `menu.run_state_word`'s, except that a `needs you`
    ending already `settled` reads `done`, and one `owed`, waiting for the seat reading,
    reads `needs you`.

    The record's own word stays the menu's.  This is the listing's, which knows what came
    after the run, so it tells the truth the seat's row tells: an ending handed back,
    acknowledged or superseded is nobody's question any more -- but one still waiting for
    its seat's next quiet prompt is that seat's own (`owed_lines`).
    """
    from . import menu
    if owed or _unsettled_attention(state, index):
        return "needs you"
    if activity is not None:
        return activity[0]
    kind = state.get("state")
    if kind in ("pass", "stopped"):
        return "done"
    if kind == "running" or transitions.landing_line(state):
        return _activity(None, state, need_note=False)[0]
    word = menu.run_state_word(state)
    return "done" if word == "needs you" and transitions.settled(state, index) else word


def status_id_cell(name, room):
    """The id as its date and time, then the slug cut at a word.

    A run id is `YYYYMMDD-HHMM-slug`; the cell keeps the whole id where it
    fits and falls back to `YYYYMMDD HHMM <slug cut at a word>` where the
    screen cannot hold it.
    """
    from . import terminal
    if terminal.cells(name) <= room:
        return name
    match = re.match(r"^(\d{8})-(\d{4})-(.*)$", name, re.DOTALL)
    if not match:
        return terminal.cut(name, room)
    date, clock, slug = match.groups()
    head = f"{date} {clock} "
    if terminal.cells(head) >= room:
        return terminal.cut(name, room)
    room -= terminal.cells(head)
    if terminal.cells(slug) <= room:
        return head + slug
    # the slug's words are dash-separated: keep whole words, never mid-word;
    # the ellipsis takes the last cell, so the words keep all but one
    current = ""
    for word in slug.split("-"):
        added = word if not current else current + "-" + word
        if terminal.cells(added) > room - 1:
            break
        current = added
    if not current:
        return head + terminal.cut(slug, room)
    return head + current + "…"


@look.one_look()
def status_rows(found, width, index=None, cfg=None, owed=(), *, activities=None):
    """The status table's header and one line group per row.

    Fixed columns with two-space gutters, sized once from the rows on screen:
    id (its date and time, then the slug cut at a word), title (all the
    remaining width, wrapped once at a word onto an indented continuation, cut
    with ` \u2026` only past that), state, worker, round, age. The state reads the
    table's words from terminal.STATES: unfinished, working, done or failed.
    The worker pair carries `self-reviewed` where the executor's own model reviews.
    Returns (header, groups): the header drawn once, each group's lines for
    one row, so the caller can print a run's detail lines indented under it.
    `index` is the listing's `supersession_index`, for `status_state_word`.
    `cfg` tells an alias from another model for the mark; without it only the
    same name marks.  The runs in `owed` wait for the seat reading (`owed_lines`).
    """
    from . import menu, terminal
    if not found:
        widths = [terminal.cells(head) for head in STATUS_HEADERS]
        return terminal.table_row(STATUS_HEADERS, widths, "", ["dim"] * 6), []
    rows = []
    for directory, state in found:
        shown = run_record.round_shown(state)
        total = state.get("rounds")
        going = state.get("state") in run_record.ACTIVE
        # a run going within its budget is in the round after the one it shows
        rnd = max(shown, min(shown + 1, total)) if going and total else shown
        if state.get("own_pr_round_pending"):
            rnd = state["own_pr_round_pending"]
        rounds = "no review" if run_record.no_review(state) else f"round {rnd}/{total or '?'}"
        if state.get("extended"):
            rounds += f" (+{state['extended']})"
        worker = f"{state.get('executor', '?')}/{state.get('reviewer', '?')}"
        if staffing.self_reviewed(state, cfg):
            worker += " self-reviewed"
        activity = (activities.get(directory) if activities is not None
                    else _activity(directory, state, index=index, summary=True, need_note=False))
        rows.append([directory.name, state.get("title") or directory.name,
                     status_state_word(state, index, directory in owed, activity=activity),
                     worker, rounds,
                     terminal.format_age(menu.run_age_secs(state))])
    fixed = [2, 3, 4, 5]
    natural = [max([terminal.cells(row[i]) for row in rows] + [terminal.cells(STATUS_HEADERS[i])])
               for i in fixed]
    # natural is [state, worker, round, age]; the title takes what is left after
    # the id, which keeps whole ids where they fit and cuts the slug at a word
    # past that. The id is a machine token that --plain, --json and the detail
    # lines already carry whole, so the title keeps its floor first and the id
    # takes the rest: one long id never starves every title in the table.
    state_texts = [terminal.state_text(row[2]) for row in rows]
    natural[0] = max([terminal.cells(line) for line in state_texts] +
                     [terminal.cells(STATUS_HEADERS[2])])
    gutter = 2
    title_min = 20
    id_budget = max(15, width - sum(natural) - gutter * 5 - title_min)
    id_room = min(max([terminal.cells(row[0]) for row in rows]), id_budget)
    title_room = width - id_room - sum(natural) - gutter * 5
    narrow = title_room < 12
    first_room = max(1, width - id_room - gutter)
    widths = [id_room, max(1, title_room), natural[0], natural[1], natural[2], natural[3]]
    if narrow:
        header = terminal.table_row(STATUS_HEADERS[:2], [id_room, first_room], "",
                                    ["dim"] * 2)
    else:
        header = terminal.table_row(STATUS_HEADERS, widths, "", ["dim"] * 6)
    groups = []
    for row, line in zip(rows, state_texts):
        cell = status_id_cell(row[0], id_room)
        if not narrow:
            kind = terminal.state_colour(row[2])
            titled = terminal.title_lines(row[1], title_room)
            group = [terminal.table_row([cell, titled[0], line, row[3], row[4], row[5]],
                                        widths, "", [None, None, kind, None, None, None])]
            if len(titled) > 1:
                group.append(" " * (id_room + gutter) + titled[1])
        else:
            titled = terminal.title_lines(row[1], first_room)
            group = [terminal.table_row([cell, titled[0]], [id_room, first_room])]
            if len(titled) > 1:
                group.append(" " * (id_room + gutter) + titled[1])
            tail = "  " + terminal.state_cell(row[2])
            worker = terminal.wrap(row[3], width - gutter)
            for part in (*worker, "  ".join(row[4:])):
                if terminal.cells(tail + "  " + part) > width:
                    group.append(tail)
                    tail = ""
                tail += "  " + part
            group.append(tail)
        groups.append(group)
    return header, groups


def status_final_check(directory, state):
    """The run's `final check:` line for `ak run status`, or None when unreadable."""
    try:
        _, body, _ = taskfile.parse_task(directory / "task.md")
        cmds = taskfile.done_when(body, directory / "task.md")
    except (OSError, config.Error):
        return None
    if state.get("scratch") or state.get("no_merge"):
        cmds = [taskfile.split_once(cmd)[0] for cmd in cmds]
    if not state.get("scratch") and not state.get("review_pr"):
        wt = state.get("worktree")
        if wt:
            try:
                cmds = gitcall.with_suite(cmds, Path(wt), state.get("target") or state.get("base"),
                                  landing=not state.get("no_merge"))
            except Exception:
                pass
    return handback.final_check_line(state, cmds)


def _completed_failed_review(state):
    """Whether `state` is a completed failed review whose saved report should still show."""
    if not isinstance(state, dict):
        return False
    if state.get("state") != "fail" or state.get("verdict") != "FAIL":
        return False
    if not run_record.finite_number(state.get("finished_at")):
        return False
    review = state.get("review")
    if run_record.no_review(state) or (isinstance(review, dict) and review.get("no_review")):
        return False
    err = " ".join((state.get("error") or "").split())
    return not err.startswith("killed: memory cap")


def _host_header():
    """The live host header, or a plain notice when host settings cannot be read."""
    try:
        return gate.host_status_line()
    except config.Error as exc:
        why = " ".join(str(exc).split())
        return f"host: settings unavailable ({why})" if why else "host: settings unavailable"


def _continue_line(state, directory):
    """Optional continuation advice, omitted when unreadable host settings hide a legacy limit."""
    try:
        return transitions.continue_line(state, directory)
    except config.Error:
        return ""


def _recovery_line(state, run_id):
    """Why a run needs recovery, and the bare resume that gives it, except where its checkout is gone
    and for a FAIL: only its `continue_line` names that one's resume."""
    reason = transitions.recovery_reason(state)
    if state.get("state") == "fail":
        return reason
    if transitions.worktree_gone(state):
        return reason.removesuffix(f"; parked: ak run resume {run_id}")
    return f"{reason}; ak run resume {run_id} offers recovery"


def status_details(directory, state, providers=None, cfg=None, index=None, owed="",
                   *, tolerate_config_error=False, activity=...):
    """The lines indented under one status row: result, record, workspace,
    and -- where the run waits -- why it stopped and what reopens it.

    `providers` and `cfg` are one listing's usage cache and config, handed
    down so a waiting run's line does not re-read them per row; `index` is its
    `supersession_index`, so a blocked note wears the row's glyph.  `owed` is
    the run's line for the seat its ending waits for (`owed_lines`), last.
    """
    paths = result_paths(directory, state)
    lines = [f"  result: {paths['result']}", f"  record: {paths['record']}",
             f"  limits: silence_minutes={state.get('silence_minutes', run_record.SILENCE_MINUTES):g}, "
             f"ceiling_hours={state.get('ceiling_hours', run_record.CEILING_HOURS):g}"]
    for role in ("workers", "reviewers"):
        if state.get(role) is not None:
            lines.append(f"  {role}: {', '.join(state[role])}")
    if paths["workspace"]:
        location = workspace_location(state, paths["workspace_present"])
        lines.append(f"  workspace: {paths['workspace']} ({location})")
    checked = status_final_check(directory, state)
    if checked:
        lines.append(f"  {checked}")
    if state.get("first"):
        lines.append("  first")
    stalled = transitions.stall_summary(state)
    if stalled:
        lines.append(f"  {stalled}")
    lines.extend(death_lines(state))
    if activity is ...:
        activity = _activity(directory, state, providers=providers, cfg=cfg)
    provider_wait = _provider_wait_activity(state)
    if activity and activity[1] and not provider_wait and not _parked_activity(state):
        lines.append(f"  {activity[1]}")
    resumed = resume_age(state)
    if resumed:
        lines.append(f"  {resumed}")
    if state.get("slot_stall"):
        lines.append(f"  {state['slot_stall']}")
    if transitions.needs_recovery(state):
        wait = activity[1] if activity and provider_wait else ""
        # a run sitting out a provider window resumes itself: the lines say
        # what it waits for, never that the owner should reach for its number
        lines.append(f"  {transitions.recovery_reason(state)}; {wait}" if wait else
                     f"  {_recovery_line(state, directory.name)}")
    note = (blocked_note(state, status_state_word(state, index, bool(owed)))
            if state.get("state") == "blocked" else "")
    if note:
        from . import terminal
        lines.append("  " + terminal.styled(note, "dim"))
    parked = parked_line(state, directory.name, activity=activity)
    if parked:
        from . import terminal
        lines.append("  " + terminal.styled(parked, "dim"))
    if handback_waiting(state):
        from . import terminal
        lines.append("  " + terminal.styled(handback_waiting(state), "dim"))
    living, ended = alive_line(state), stop_note(state)
    if living or ended:
        from . import terminal
        if living:
            lines.append("  " + terminal.styled(living, "dim"))
        if ended:
            lines.append("  " + terminal.styled(ended, "dim"))
    onward = (_continue_line(state, directory) if tolerate_config_error
              else transitions.continue_line(state, directory))
    if onward:
        lines.append(f"  {onward}")
    if owed:
        lines.append(f"  {owed}")
    return lines


def owed_lines(found, seat, wanted):
    """The line under each of `found` whose ending waits for `seat`, the one reading
    (`handback.waits`), matched as `runs_by_seat` matches it: that seat's listing points to
    the look by id, and that look prints the line, including a recorded routine delivery
    or live notice, then records it as handed back (`handback.printed_at_look`).  A listing
    records nothing: `head` can cut it before its row is read.
    """
    owed = {}
    for directory, state in transitions.runs_by_seat(found).get(seat, []) if seat else ():
        if wanted:
            line = handback.look_line(directory, state)
        elif handback.waits(state):
            line = f"its ending waits for you: ak run status {directory.name}"
        else:
            continue
        if line:
            owed[directory] = line
    return owed


def size_summary_line(repo):
    """One line per repository for `ak run status --history`: median rounds overall,
    over long tasks and over many-pointed ones, so the orchestrator sizes the next task
    from what this repository's last twenty actually took -- and the AGENTS.md its last
    run's workers were handed, against the most a harness reads of it."""
    summary = history.size_summary(repo)
    if summary is None:
        return None

    def med(value):
        return f"median {value:g} rounds" if value is not None else "–"

    overall, words, points = summary
    line = (f"{repo}: last {history.SUMMARY_TASKS} tasks: {med(overall)} · "
            f"over {history.SUMMARY_WORDS} words: {med(words)} · "
            f"over {history.SUMMARY_POINTS} points: {med(points)}")
    rules, ceiling = history.rules_size(repo), config.instruction_ceiling()
    if rules:
        line += f" · AGENTS.md {rules:,} bytes" + (f" of {ceiling[0]:,}" if ceiling else "")
    return line


def _if_free(directory, operation, *args, **kwargs):
    # A Git filter can ask for status while the save holding this lock waits for Git.
    with ExitStack() as held:
        try:
            held.enter_context(run_record.recovery_lock(directory, wait=False))
        except OSError:  # Even a read-only runs directory can show the last receipt.
            return None
        return operation(directory, *args, **kwargs)


def _valid_boot(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_ticks(value):
    return type(value) is int and value >= 0


def _status_active(state):
    """Status-only liveness check: leave a live PID alone when a partial or damaged
    fingerprint neither identifies nor disproves it."""
    saved = state.get("process_identity")
    if saved is None or (isinstance(saved, dict)
                         and _valid_boot(saved.get("boot"))
                         and _valid_ticks(saved.get("ticks"))):
        return run_record.process_active(state)
    pid = state.get("pid")
    if not host.alive(pid):
        return False
    current = host.process_identity(pid)
    if current is None:
        stat = host.proc_stat(pid)
        return stat is None or not stat.exited
    if isinstance(saved, dict) and isinstance(current, dict):
        boot, cur_boot = saved.get("boot"), current.get("boot")
        if _valid_boot(boot) and _valid_boot(cur_boot) and boot != cur_boot:
            return False
        ticks, cur_ticks = saved.get("ticks"), current.get("ticks")
        if _valid_ticks(ticks) and _valid_ticks(cur_ticks) and ticks != cur_ticks:
            return False
    raise run_record.UnreadableIdentity("incomplete process_identity")


def _reap(directory, state):
    seen = [None]

    def active(current):
        seen[0] = current
        return _status_active(current)

    try:
        current = _if_free(directory, handback.reap, state, active=active)
    except run_record.UnreadableIdentity:
        current = seen[0]  # Show the locked receipt without acting on the PID.
    return current if current is not None else run_record.read_state(directory) or state


def _status_activities(found, now, index, cfg, summary, owed):
    """Compute every row's activity once, projecting landing rows before sorting any line."""
    from . import terminal
    activities, pending, requested, checks = {}, [], {}, {}
    for d, s in found:
        if transitions.landing_line(s):
            try:
                word, note, want = _project_landing(d, s, now, checks=checks)
            except (run_record.StopRequested, gitcall.Stopped):
                raise
            except Exception:
                activities[d] = ("unknown", "activity unavailable")
                continue
            if want is None:
                activities[d] = (word, note)
            else:
                name, line = want
                pending.append((d, s, note, name, line))
                if _valid_line(line):
                    requested.setdefault(line, set()).add(name)
        elif activity := _activity(d, s, now, index, cfg=cfg, summary=summary, owed=d in owed, checks=checks):
            activities[d] = activity
    # A provider wait can take precedence over a check on the same row.
    checks = {d: task for d, task in checks.items() if d in activities and activities[d][0] == "working"}
    check_activity.distinguish(checks.values())
    for d, task in checks.items():
        with check_activity._optional():
            activities[d] = "working", terminal.plain(" ".join(filter(None, (task.reason, task.age))))
    for d, s, note, name, line in pending:
        try:
            activities[d] = _finish_landing(
                s, now, note, name, line, requested.get(line) if _valid_line(line) else None)
        except (run_record.StopRequested, gitcall.Stopped):
            raise
        except Exception:
            activities[d] = ("unknown", "activity unavailable")
    return activities


def _print_rows(rows):
    # Encode everything before writing, so a bad row still prints nothing. Smaller writes
    # avoid a second copy of the entire history as bytes. Each batch keeps its leading newline.
    step = math.isqrt(len(rows)) or 1
    parts = [json.dumps(rows[i:i + step], indent=2)[1:-2] for i in range(0, len(rows), step)]
    for i, part in enumerate(parts):
        print("," if i else "[", part, sep="", end="")
    print("\n]" if parts else "[]")


@look.one_look()     # one look at the runs: its rows and the history under them read each record once
def cmd_status(argv):
    if "--tests" in argv:
        if argv != ["--tests"]:
            raise config.Error("usage: ak run status --tests")
        return tests_status()
    show_history, machine = "--history" in argv, "--json" in argv
    plain, why = "--plain" in argv, "--why" in argv
    pending = "--pending" in argv
    args = [arg for arg in argv
            if arg not in ("--history", "--json", "--plain", "--why", "--pending")]
    if len(args) > 1 or any(arg.startswith("-") for arg in args):
        raise config.Error(
            "usage: ak run status [ID] [--history] [--why] [--plain] [--json] [--tests] [--pending]")
    wanted = args[0] if args else None
    receipts = [(d, jobs.read_job(d)) for d in jobs.job_dirs()]
    receipts = [(d, job) for d, job in receipts if job and isinstance(job.get("tasks"), list)]
    # A seat reads its own work after a compaction or a resume, not the whole host's;
    # `ak orch list` tallies every seat's, and any run still shows by its id.
    caller = config.current_session()
    seat = None if wanted else caller
    if seat:
        # a job names the seat it was launched from `seat`; it resolves as a run's does
        owned = {d for d, _ in transitions.runs_by_seat(
            (d, {"launched_session": job.get("seat")}) for d, job in receipts).get(seat, [])}
        receipts = [(d, job) for d, job in receipts if d in owned]
    from . import menu
    resolved = {}

    def superseding(states=None):
        # A replacement can come from any seat. Only a listing already has all the records.
        if states is None:
            states = map(_listed_record, run_record.run_dirs())
        return transitions.supersession_index(
            state for state in states if state and not menu.smoke_run(state, resolved))

    if wanted:
        for directory, job in receipts:
            if directory.name == wanted:
                if pending and not job.get("handback_pending"):
                    print("[]" if machine else "no pending result")
                    return 0
                if machine:
                    print(json.dumps(job_row(directory, job), indent=2))
                    return 0
                index = superseding()
                print(gate.host_status_line())
                alive = jobs.reap_job(directory, job)
                shown = jobs.job_now(job, alive, transitions.report_config(), index, reap=_reap)
                print(jobs.job_block_line(shown))
                if not alive:
                    print(jobs.job_gone_line(directory, job))
                for task in shown["tasks"]:
                    line = f"  {task['name']} {task['state']} {task.get('run_id') or '-'}"
                    if task.get("verdict_line"):
                        line += f"  {task['verdict_line']}"
                    print(line)
                if waiting := job_handback_waiting(job):
                    print(f"  {waiting}")
                print(f"  record/log: {jobs.receipt_path(directory)} {directory}/log.txt")
                return 0
    dirs = run_record.run_dirs()
    failed_review = False
    if wanted:
        dirs = [d for d in dirs if d.name == wanted]
        if not dirs:
            raise config.Error(f"no such run: {wanted} (looked in {config.RUNS})")
        # Showing an ending by id marks it looked at. A scheduled error is still
        # working: inspecting its retry does not acknowledge the ending.
        try:
            looked = _if_free(dirs[0], transitions.mark_looked_at)
        except (OSError, ValueError):
            looked = False  # A full disk must still let the owner read the ending.
        failed_review = not machine and _completed_failed_review(run_record.saved(dirs[0]))
    if not machine:
        # The header reads the live host, so it prints only once the target
        # resolved: an unknown id errors without any host inspection.
        print(_host_header() if failed_review else gate.host_status_line())
        if seat:
            # an empty answer here is this seat's, never the host's
            print(f"seat {seat}'s runs only; ak orch list shows every seat's")
    found, hidden = [], 0
    # Every record is read on each listing, about 2 s on a home of 7,800 runs: the owner's call
    # on 6 Dec 2026, "Stop here".  A kept, smaller copy of each run's facts would list in under
    # 0.5 s; two tries at one (4 Dec 2026) failed review on what such a copy must keep right.
    # The records stay near 30 days of work: gc removes a run's directory `gc.RUN_DIR_AGE` on,
    # once its session is gone.
    def saved(directory):
        return look.once(run_record._seen(directory), lambda: _listed_record(directory))

    records = [(directory, saved(directory)) for directory in dirs]
    index = None
    if not wanted and not machine:
        index = superseding(state for _, state in records)
    if seat:
        records = transitions.runs_by_seat((d, s) for d, s in records if s).get(seat, [])
    for directory, state in records:
        # the smoke suite's own runs are the toolkit testing itself, as on the menu;
        # naming one by id still shows it
        if state and not wanted and menu.smoke_run(state, resolved):
            continue
        state = _reap(directory, state) if state else {"run_id": directory.name, "state": "unreadable"}
        if wanted and not machine:
            # A resume can change the record before _reap. A merged run has no replacement.
            if not state.get("merged") and state.get("state") not in _NO_SUPERSESSION:
                index = superseding()
            if looked:
                # the look that just acknowledged an ending still shows it as it found it
                state = {**state, "recovery_acknowledged_at": None}
        # An admitted error or merge wait still belongs to the tick. Once admission
        # ends it ages out of the listing like any other ending, stale stamp or not.
        kind = state.get("state")
        live = kind in ("waiting", "error") and transitions.going(state)
        if (not wanted and not (show_history or pending)
                and kind not in (*run_record.ACTIVE, "stalled", "unreadable")
                and not actionable(state) and not live
                and (ended := _run_date(state, machine)) is not None and ended < time.time() - gc.GC_AGE
                and (machine or kind == "stopped" or not behind.for_run(directory.name, state))):
            hidden += 1
            continue
        found.append((directory, state))
    receipts.sort(key=lambda pair: _date(pair[1].get("started_at")) or 0, reverse=True)
    if pending:
        found = [(d, s) for d, s in found if handback_waiting(s)]
        receipts = [(d, job) for d, job in receipts if job.get("handback_pending")]
    found.sort(key=lambda pair: status_key(pair, machine), reverse=True)
    if machine:
        rows = [job_row(d, job) for d, job in receipts] if pending and not wanted else []
        if found:
            with history.run_reader() as lookup:
                for directory, state in found:
                    row = lookup(state.get("run_id") or directory.name) or {}
                    shown = {**row, **state, "paths": result_paths(directory, state)}
                    # The run saves its closing sample. History can have a higher one from mid-run.
                    peak, last = row.get("peak_rss_mb"), state.get("peak_rss_mb")
                    if host._usable_mb(peak) and (not host._usable_mb(last) or peak > last):
                        shown["peak_rss_mb"] = peak
                    rows.append(shown)
        _print_rows(rows)
        return 0
    owed = owed_lines(found, caller, wanted)
    shown_jobs = 0
    if not wanted:
        now = time.time()
        job_cfg = transitions.report_config() if receipts else None
        for directory, job in receipts:
            finished = _date(job.get("finished_at"))
            # finished jobs older than the run history window are history, like old runs
            if not (show_history or pending) and finished is not None and now - finished > gc.GC_AGE:
                continue
            alive = jobs.reap_job(directory, job)
            shown = jobs.job_now(job, alive, job_cfg, index, reap=_reap)
            print(jobs.job_block_line(shown))
            if not alive:
                print(jobs.job_gone_line(directory, job))
            for task in shown["tasks"]:
                if task.get("verdict_line"):
                    print(f"  {task['verdict_line']}")
            if waiting := job_handback_waiting(job):
                print(f"  {waiting}")
            shown_jobs += 1
    if not found and not shown_jobs:
        print(f"no current runs in {config.RUNS}")
    now = time.time()
    summary = not (plain or wanted or why)
    if plain:
        cfg = transitions.report_config()
    else:
        try:
            cfg = config.load()
        except config.Error:
            cfg = None
    activities = _status_activities(found, now, index, cfg, summary, owed)
    if plain:
        for d, state in found:
            outcome = status_word(state, cfg)
            if activity := activities.get(d):
                word = status_state_word(state, index, d in owed, activity=activity)
                step = activity[1]
                if d not in owed and _provider_wait_activity(state):
                    word, step = step, ""
            else:
                word = state.get("state", "?")
                step = step_word(state)
            line = (f"{d.name:<40} {word:<11} {str(state.get('verdict')):<5} "
                    f"{executor_line(state)}/{state.get('reviewer', '?')}  "
                    f"{state.get('branch') or 'scratch'}")
            if run_record.no_review(state):
                line += "  no review"
            if state.get("extended"):
                line += (f"  round {run_record.round_shown(state)}/{state['rounds']} "
                         f"(+{state['extended']})")
            stalled = transitions.stall_summary(state)
            if stalled:
                line += f"  {stalled}"
            if transitions.needs_recovery(state):
                line += f"  {_recovery_line(state, d.name)}"
            if state.get("state") == "blocked":
                line += f"  blocked: {' '.join((state.get('error') or '').split())}"
            if state.get("pr"):
                line += f"  {outcome} {state['pr']}"
            elif outcome:
                line += f"  {outcome}"
            if step:
                line += f"  {step}"
            if staffing.self_reviewed(state, cfg):
                line += "  self-reviewed"
            resumed = resume_age(state, now)
            if resumed:
                line += f"  {resumed}"
            waiting = handback_waiting(state)
            if waiting:
                from . import terminal as _terminal
                line += f"  {_terminal.styled(waiting, 'dim')}"
            print(line)
            if d in owed:
                print(f"  {owed[d]}")
            if state.get("first"):
                print("  first")
            living, ended = alive_line(state), stop_note(state)
            if living or ended:
                from . import terminal as _terminal
                if living:
                    print("  " + _terminal.styled(living, "dim"))
                if ended:
                    print("  " + _terminal.styled(ended, "dim"))
            if why:
                print(f"  limits: silence_minutes={state.get('silence_minutes', run_record.SILENCE_MINUTES):g}, "
                      f"ceiling_hours={state.get('ceiling_hours', run_record.CEILING_HOURS):g}")
            paths = result_paths(d, state)
            print(f"  result: {paths['result']}  record/logs: {d}")
            if paths["workspace"]:
                location = workspace_location(state, paths["workspace_present"])
                print(f"  workspace: {paths['workspace']} ({location})")
            checked = status_final_check(d, state)
            if checked:
                print(f"  {checked}")
            for death in death_lines(state):
                print(death)
            onward = (_continue_line(state, d) if failed_review
                      else transitions.continue_line(state, d))
            if onward:
                print(f"  {onward}")
    else:
        from . import terminal
        header, groups = status_rows(found, terminal.content_width(), index, cfg, owed,
                                     activities=activities)
        if wanted or why:
            # one id, or every run with --why: each run's lines indented under
            # its own row, never in one block after the table.
            if groups:
                print(header)
            for (directory, state), group in zip(found, groups):
                print("\n".join(group))
                for line in status_details(directory, state, cfg=cfg, index=index,
                                           owed=owed.get(directory, ""),
                                           tolerate_config_error=failed_review,
                                           activity=activities.get(directory)):
                    print(line)
        elif found:
            print(header)
            for (directory, state), group in zip(found, groups):
                print("\n".join(group))
                activity = activities.get(directory)
                notice = owed.get(directory) or handback_waiting(state)
                if directory in owed:
                    print(f"  {notice}")
                elif blocked_note(state):
                    word = status_state_word(state, index)
                    print("  " + terminal.styled(blocked_note(state, word), "dim"))
                elif notice:
                    print("  " + terminal.styled(notice, "dim"))
                if activity and activity[1] and not _parked_activity(state):
                    print(f"  {activity[1]}")
                parked = parked_line(state, directory.name, activity=activity)
                if parked and (activity or not notice):
                    print("  " + terminal.styled(parked, "dim"))
                resumed = resume_age(state, now)
                if resumed:
                    print(f"  {resumed}")
                if state.get("first"):
                    print("  first")
                living, ended = alive_line(state), stop_note(state)
                if living:
                    print("  " + terminal.styled(living, "dim"))
                if ended:
                    print("  " + terminal.styled(ended, "dim"))

    if not wanted:
        print(f"{hidden} older run(s) hidden; ak run status --history [--json] shows full history")
    if show_history and not wanted and not machine:
        print("\n".join(scoreboard.render()))
        for repo in history.finished_repos():
            line = size_summary_line(repo)
            if line:
                print(line)
    if wanted and owed:
        # printed first, recorded after, and no lock held while it wrote: a look whose
        # output never got out records nothing
        sys.stdout.flush()
        for directory, state in found:
            if directory in owed:
                _if_free(directory, handback.printed_at_look, state)
    return 0


def tests_status():
    """An on-demand audit of existing records; proposals never change files."""
    from . import landing_report, suite_times, terminal
    cwd = Path.cwd()
    code, top, err = gitcall.tool_run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                                      decode=os.fsdecode)
    if code != 0:
        raise (gitcall.Stopped if gitcall.stopped(code, err) else config.Error)(
            f"git rev-parse --show-toplevel failed: {err.strip()}")
    label = os.fsencode(Path(top.removesuffix("\n")).name)
    times = suite_times.read(suite_times.handed(cwd, ref=None))
    reds, target, days = history.test_audit(label.decode(errors="surrogateescape"))
    rows = []
    for name in times.keys() | reds.keys():
        seconds = times.get(name)
        red = reds.get(name, {})
        flakes, catches, main_red = (red.get(key, 0) for key in ("flakes", "catches", "main_red"))
        proposals = []
        if seconds is not None and target is not None and seconds > target:
            proposals.append("split")
        if flakes and not catches:
            proposals.append("investigate flake")
        rows.append([name, f"{seconds:.1f}s" if seconds is not None else "–",
                     str(flakes), str(catches), str(main_red), "; ".join(proposals)])
    rows.sort(key=lambda row: (not row[-1], -times.get(row[0], -1), row[0]))
    heads = ["test", "time", "flakes", "catches", "main red", "proposal"]
    widths = [max(terminal.cells(row[i]) for row in [heads, *rows]) for i in range(6)]
    room = terminal.layout_width()
    widths[0] = max(1, room - 10 - sum(widths[1:]))
    narrow = room < 60 or widths[0] < 10
    lines = [] if narrow else [terminal.table_row(heads, widths, kinds=["dim"] * 6)]
    for row in rows:
        row[0] = suite_times.shown(row[0])
        if narrow:
            lines.extend(terminal.wrap(row[0], room))
            detail = (f"{row[1]}  {row[2]} flakes  {row[3]} catches  {row[4]} main red"
                      + (f"  {row[5]}" if row[5] else ""))
            lines.extend("  " + line for line in terminal.wrap(detail, room - 2))
        else:
            for i, name in enumerate(terminal.wrap(row[0], widths[0])):
                lines.append(terminal.table_row([name, *(row[1:] if i == 0 else [""] * 5)], widths))
    landing = landing_report.render(cwd, room)
    if landing:
        lines[:0] = [*landing, *([""] if lines else [])]
    title = terminal.plain(label.decode(errors="backslashreplace"))
    summary = f"{title} tests: {len(rows)} files, {days:.1f} days of rows"
    if summary not in terminal.header_line(summary, time.strftime("%H:%M")):
        lines[:0] = terminal.wrap(summary, room)
    terminal.frame(summary, lines, keyline="")
    return 0
