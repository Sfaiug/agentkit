"""`ak run stop` and `ak run clean`: ending a run deliberately, and what a seat's stop takes.

A stop writes the record first, then ends the loop and everything it started, then takes
the checkout unless kept. `ways_out` names the commands that settle a parked run.
`recorded_ending` decides whether recorded work lets a seat's turn end, and `live_unrecorded`
and `untested` send back one it lets end, hiding how the plan, the session's record and ak's
state decide them.
"""

import os
import subprocess
import time
from pathlib import Path

from . import config, guard, handback, orch, run, transitions, watch, worker, worktrees
from . import job as jobs
from . import record as run_record


def _ending_work(name, records):
    """The run census and this seat's records, keeping native reads and supplied reads apart;
    a census read here is every reader's (`record.runs`), so only read."""
    supplied = records
    if records is None:
        try:
            records = run_record.runs()
        except OSError:
            records = []
    mine, resolved = [], {}
    for directory, state in records:
        owner = state.get("launched_session") or state.get("session")
        if supplied is not None or owner != name:
            try:
                owner = transitions.launched_session(state, resolved)
            except config.Error:
                continue
        if owner == name:
            mine.append((directory, state))
    return records, mine


def owed(name):
    """Whether the seat owes work: an open line in its plan (`plan.is_open`), or a plan nothing
    can read, which proves nothing done.  Read without the plan's lock:
    a harness hook never waits on it, and every plan write is a whole-file replace."""
    return owed_line(name) is not None


def owed_line(name, check=True):
    """The first line the seat owes, in its plan's own words, else, where `check`, the done
    check a plan with every line done owes (`done_check.owed`); "" for a plan nothing can read,
    which proves nothing done either; None where it owes nothing."""
    from . import done_check, plan
    try:
        text = plan.lines(name)
        for line in text:
            if plan.is_open(line):
                found = plan.LINE.match(line.strip())
                return found["what"] if found else plan.BOX.sub("", line, count=1).strip()
    except config.Error:
        return ""
    return done_check.OWED if check and done_check.owed(name, text) else None


# The owner, 26 Oct 2026: work done straight on the live host involves no run, so a seat could
# finish a whole job there with no plan and read `idle`; the turn goes back once to write it down.
LIVE_LINE = ("You reached the live host this turn and your plan has no open line. Write what you "
             "changed there with ak plan add \"<outcome>\" --check '<command>': a check that "
             "already passes is written done. If you only read there, end your turn again.")


def live_unrecorded(name):
    """LIVE_LINE where the seat's own ssh reached the live host this turn (`guard.reached_live`)
    and its plan has no open line, else None.  Its callers send it back once a turn, past
    nothing that ends a turn first (`recorded_ending`)."""
    from . import plan
    try:
        written = any(plan.is_open(line) for line in plan.lines(name))
    except config.Error:
        return None     # a plan nothing can read shows nothing missing from it
    return LIVE_LINE if not written and guard.reached_live(name) else None


# The owner, 16 Nov 2026, of a round running the change's tests: "And make sure this also happens
# for new repos we work on".  Being told at `ak orch project` is not made sure.
UNTESTED_LINE = ("The suite of {checkout} reports no tests to ak: {runner}. Write that outcome "
                 "into your plan and build it.")


def untested(name, records=None):
    """UNTESTED_LINE naming the first checkout `suite_times.unreported` names -- the one the
    seat is filed under, as its session's record holds it (`repo`), then each checkout a done
    line of its plan names (`plan.place`), in the plan's order, then the `repo` of each run of its
    own (`_ending_work`) whose record holds it `merged`, in run-id order, each asked once --
    where the seat's plan holds done work and no open line, else None.  `records` is the census
    its caller holds (`recorded_ending`).  Its callers send it back at every such turn's end,
    past nothing that ends a turn first, and keep nothing, so it stops by itself once that no
    longer holds."""
    from . import plan, suite_times
    try:
        seat = config.session_record(config.resolve_session(name)) or {}
        repo = seat.get("repo")
        text = plan.lines(name) if isinstance(repo, str) and repo else ()
    except config.Error:
        return None     # a seat or plan nothing can read shows nothing done
    if not any(plan.BOX.match(line) for line in text) or any(plan.is_open(line) for line in text):
        return None

    def same(path):
        try:
            return Path(path).resolve()
        except (OSError, RuntimeError, ValueError):
            return Path(path)

    def checkouts():
        yield repo
        for project in dict.fromkeys(found["project"] for line in text
                                     if (found := plan.LINE.match(line.strip()))):
            checkout = plan.place(name, project)
            if checkout is not None:
                yield str(checkout)
        # a run launched before this seat was made, or at no time on record, is a gone seat's
        # whose name it took; a merge its record does not hold yet names nothing until it does.
        created = watch._stamp(seat.get("created"))
        _, mine = _ending_work(name, records)
        for _, state in sorted(mine, key=lambda run: Path(run[0]).name):
            launched = transitions.launched_at(state)
            if (state.get("merged") is True and isinstance(state.get("repo"), str)
                    and launched is not None and created is not None and launched >= created):
                yield state["repo"]

    seen = set()
    for checkout in checkouts():
        key = same(checkout)
        if key in seen:
            continue
        seen.add(key)
        if suite_times.unreported(checkout):
            return UNTESTED_LINE.format(checkout=checkout, runner=suite_times.RUNNER)
    return None


DONE_ASKING = ("Your plan is done: every line is proven, and the owner has written nothing since, "
               "so a question would hold only their attention. Say it in your last message "
               "instead; they read it when they come back.")


def question_refused(name):
    """Why the seat's question prompt goes nowhere, or None where it may ask: its plan is done
    (`plan.finished`) and the owner has written nothing in its conversation since the plan's
    last write, which ticked its last line, so the question would block nothing but the owner.
    A word from the owner since opens new work to align on, and a run of its own parked
    undecided is the seat's to settle, which the owner may be asked about."""
    from . import notify, plan
    if plan.finished(name) is None:
        return None
    try:
        done_at = plan.path(name).stat().st_mtime
    except (OSError, config.Error):
        return None     # a plan nothing can date proves nothing done
    if any(at > done_at for at in notify.owner_said(name)):
        return None
    if _parked(*_ending_work(name, None)):
        return None
    return DONE_ASKING


def _going(directory, state):
    """Whether the run keeps its seat working (`transitions.going`), a loop the tick brings back
    (`watch.comes_back`) as much as one that runs."""
    return transitions.going(state) or watch.comes_back(state, directory, time.time())


def _parked(records, mine):
    """Those of the seat's runs parked undecided: ended unsettled, or stalled."""
    return [(directory, state) for directory, state in mine
            if (not _going(directory, state) or state.get("state") == "stalled")
            and transitions.unfinished(state, records)]


def recorded_ending(name, records=None, *, question=False, since=None):
    """(the turn may end, parked records), from the evidence its caller can see.

    The native hook reads parked work, then the plan, then fresh wait receipts; the tick
    supplies its existing census. A question stands past an unnamed seat's name
    (`config.name_owed`), which holds everything else, and past parked work, which holds a
    plan that owes nothing and every live wait. `since` retains the prompt hook's wait on
    work launched in this turn even after it ends.
    """
    if question:
        return True, []
    if config.name_owed(name):
        return False, []
    supplied = records
    records, mine = _ending_work(name, records)
    parked = _parked(records, mine)
    if parked:
        return False, parked
    if not owed(name):
        return True, []     # nothing is owed: no open line in the plan, so the stop stands
    if supplied is None:
        _, mine = _ending_work(name, None)
    for directory, state in mine:
        if _going(directory, state) or watch.awaiting_live(state):
            return True, []
        if since is not None and state.get("state") not in ("error", "waiting"):
            for key in ("started_at", "queued_at"):
                stamp = watch._stamp(state.get(key))
                if stamp is not None and stamp >= since:
                    return True, []
    return bool(jobs.job_waiting(name) or watch.waiting_on(name)), []


def stoppable(state):
    """Whether `ak run stop` takes this run: unfinished work, or an `error`.

    `error` reads ended but the tick retries it hourly: stopping one is its owner's off-switch
    for the ladder, the way stopping a waiting run ends its wait.
    Every other ending sits inert, so there is nothing to stop.
    """
    return state.get("state") not in run_record.ENDED or state.get("state") == "error"


def ways_out(state, run_dir):
    """The commands that settle a parked run, each only where it is taken.

    `ak run status` marks an ending looked at (`mark_looked_at`), `ak run stop` ends what is
    `stoppable`, and `ak run resume` carries on what `resume_run` would: a FAIL at its round
    budget only with the `--rounds` its `continue_line` names, and nothing whose checkout is
    gone.
    """
    run_id = Path(run_dir).name
    ways = [f"ak run status {run_id}"] if state.get("state") in run_record.ENDED else []
    if transitions.failed_at_budget(state):
        onward = transitions.continue_line(state, run_dir)
        ways += [onward.removeprefix("continue: ")] if onward else []
    elif not state.get("worktree") or Path(state["worktree"]).is_dir():
        ways.append(f"ak run resume {run_id}")
    if stoppable(state):
        ways.append(f"ak run stop {run_id}")
    return ways


def cmd_clean(argv):
    if len(argv) != 1 or Path(argv[0]).name != argv[0] or argv[0] in (".", ".."):
        raise config.Error("usage: ak run clean <runid>")
    run_dir = config.RUNS / argv[0]
    if not (run_dir / "run.json").exists():
        raise config.Error(f"no such run: {argv[0]} (looked in {config.RUNS})")
    state = run_record.read_state(run_dir)
    if state is None:
        raise config.Error(f"{argv[0]}: cannot read {run_dir / 'run.json'}")
    if state.get("scratch"):
        workspace = state.get("worktree")
        if not isinstance(workspace, str) or not Path(workspace).is_dir():
            print(f"{argv[0]}: its workspace is gone; result.md lists what was there")
            return 0
        print(f"{argv[0]}: ran in the scratch workspace {workspace}; its files are "
              "the deliverable, so nothing is removed")
        return 0
    repo, worktree = state.get("repo"), state.get("worktree")
    if not repo or not worktree:
        raise config.Error(f"{argv[0]}: run.json records no worktree; nothing to remove")
    wt = Path(worktree)
    if wt == Path(repo):
        print(f"{argv[0]}: ran with --no-worktree; nothing to remove")
        return 0
    told = []
    if not worktrees.stop_checkout(state, told.append, keep_branch=True, run_dir=run_dir):
        raise config.Error(f"{argv[0]}: " + "; ".join(line.removeprefix("WARN ") for line in told))
    with handback.delivery_lock(run_dir):
        # its result may open with a resume, which needs the checkout; a PASS never does, and
        # refreshed under a config that cannot be read it would say FAIL
        ended = run_record.read_state(run_dir) or state
        if ended.get("state") != "pass" and (run_dir / "result.md").exists():
            handback.save_result(run_dir, opening=handback.result_opening(run_dir, ended))
    branch = state.get("branch", "?")
    outcome = "removed" if run_record.branch_gone(state) else "kept"
    print(f"{argv[0]}: removed worktree {wt}; branch {branch} {outcome}")
    return 0


def marker_pids(run_id):
    """Pids still carrying this run's marker, except this process and its ancestors."""
    return worker.marked_pids(worker.run_marker(run_id))


def stop_owned_runs(name):
    """Stop every unfinished run this seat launched, the way `ak run stop` stops one.

    The last half of a seat stop, run once the seat has ended, outside its lock:
    each run costs up to STALL_KILL_WAIT inside kill_tree, and nothing it touches
    is the seat's state. A run that refuses is named and left; the seat has ended.
    """
    for run_dir in transitions.seat_runs(name):
        try:
            cmd_stop([run_dir.name])
        except config.Error as exc:
            print(f"could not stop {run_dir.name}: {exc}")
        except (OSError, ValueError, KeyError, TypeError):
            print(f"could not stop {run_dir.name}")


@worktrees.removal_pass()
def release_session(name):
    """Stop every unfinished run this seat launched, and drop every checkout it still owns.

    Run directories stay for their results. Browser tabs the seat or those runs
    opened close here; a tab with no recorded opener is not theirs to close.
    The branches go with the checkouts: ending the seat is the deliberate stop
    that takes everything connected to it.
    """
    from . import browser
    stop_owned_runs(name)
    ids = []
    try:
        dirs = run_record.run_dirs()
    except OSError:
        dirs = []
    for run_dir in dirs:
        try:
            state = run_record.read_state(run_dir)
        except (OSError, ValueError):
            continue
        if not state:
            continue
        try:
            if transitions.launched_session(state) != name:
                continue
        except config.Error:
            continue
        ids.append(run_dir.name)
        if state.get("state") not in run_record.ENDED:
            continue
        # A failed lookup can leave the checkout gone. Only a branch named by
        # this drop proves deletion. Leave earlier marks on the receipt intact.
        branch = run_record.text(state, "branch")
        state.pop("branch_removed", None)
        if not worktrees.drop_checkout(state, keep_branch=False, run_dir=run_dir):
            continue
        if not branch or state.get("branch_removed") != branch:
            continue
        try:
            with run_record.record(run_dir) as current:
                if (worktrees._same_ending(state, current)
                        and transitions.launched_name(current) == transitions.launched_name(state)
                        and not run_record.branch_gone(current)):
                    current["branch_removed"] = True
        except (OSError, ValueError, TypeError):
            pass
    try:
        browser.close_owned(session=name, runs=ids)
    except (OSError, ValueError, TypeError):
        pass


def stop_line(run_id, state):
    """The one line a stop prints of the run as `state` records it: what ended, and -- when
    kept -- the `from:` line.

    The `from:` line is only advertised while its branch exists to relaunch from, with a review left;
    a removed branch leaves the run's name on the line and nothing unusable after it.
    Removed is git's word, the branch it deleted as the stop that took it recorded it
    (`end`): until then -- that stop still cleaning up, a branch its lookup did not find, or
    only a seat's release saying it went -- the removal is unconfirmed.
    """
    branch = state.get("branch")
    if not branch:
        return f"stopped {run_id}"
    if state.get("stop_kept"):
        return f"stopped {run_id}: branch {branch} kept; " + (
            "its reviews are spent: split or redesign the task" if transitions.change_spent(state)
            else f"relaunch with from: {branch}")
    if state.get("branch_removed") == branch:
        return f"stopped {run_id}: branch {branch} removed"
    return f"stopped {run_id}: branch {branch} removal unconfirmed"


def _stop_processes(run_id, state, log):
    # The record already says stopped, so whatever notices the dead children aborts
    # instead of replacing it. The scope and marker both catch escaped grandchildren.
    pid = state.get("pid")
    if orch.user_manager() and pid == os.getpid():
        # A waited stop of the loop's own unit would end this call before cleanup finishes.
        orch.stop_scope(f"agentkit-run-{run_id}", log, wait=False)
    elif orch.user_manager():
        unit = f"agentkit-run-{run_id}"
        for suffix in (".scope", ".service"):
            try:
                subprocess.run(["systemctl", "--user", "stop", f"{unit}{suffix}"],
                               capture_output=True, encoding="utf-8", errors="replace",
                               env=orch.bus_env(), timeout=orch.SLICE_WAIT)
            except (OSError, subprocess.SubprocessError):
                pass
    # Only a run of its own is ended by its tree: a task whose pid is still its live
    # scheduler's is ended by its marker below, and a task resumed by hand -- a new
    # pid under an old stamp -- is ended by its tree like any run of its own.
    if not jobs.job_scheduler_owns(run_id, state) and isinstance(pid, int) and pid > 0 \
            and pid != os.getpid() and run_record.process_active(state):
        try:
            watch.kill_tree(pid, log)
        except (OSError, ValueError):
            pass
    for member in marker_pids(run_id):
        try:
            watch.kill_tree(member, log)
        except (OSError, ValueError):
            pass


def end(run_dir, *, keep, why, log=None, extra=None, owner_check=False, only_if=None):
    """End that run: its record first (`stopped`, under the lock, `why` its error and `extra`
    on it), then its loop and everything it started, then its checkout unless `keep`.  The
    state as recorded; a run already stopped as it stands; None where the run had ended
    already, or where `only_if` no longer holds of the record read under the lock, so there
    was nothing to stop.  A callable `keep` sees that same record, including any save failure
    since the job listed its runs.  `owner_check` is the command's: only the seat a run belongs
    to stops it by hand, while ak's own stops are anybody's."""
    run_id = run_dir.name
    log = log or run.note_in(run_dir / "log.txt")
    with run_record.recovery_lock(run_dir):
        current = run_record.read_state(run_dir) or {}
        if owner_check:
            config.check_stop_owner(current.get("launched_session") or current.get("session"))
        if current.get("state") == "stopped":
            return current
        if not stoppable(current) or (only_if and not only_if(current)):
            return None
        if callable(keep):
            keep = keep(current)
        kept = bool(keep or not worktrees.checkout_removable(current))
        current.update(state="stopped", verdict="STOPPED", finished_at=time.time(),
                       error=why, reported=True, stop_kept=kept)
        for key in ("recovery_pending", "recovery_notified", "recovery_acknowledged_at",
                    "handback_pending", "handback_wait_reason", "handback_note",
                    "pending_inbox", "quota_dry", "refusal_retry",
                    "waiting_for", "login_resume_at", "login_back_at", "stall_resume_at",
                    "resume_after", "error_retry_at", "error_retries", "error_since", "waiting_on",
                    "waiting_resume_at", "slot_waiting", "launch_pending", "launch_started_at",
                    "launch_owner", "resume_from"):
            current.pop(key, None)
        current.update(extra or {})
        run_record.save_state(run_dir, current)
        _stop_processes(run_id, current, log)
        transitions.history_finish(current, log)
        try:
            handback.redress_seat(transitions.launched_session(current))
        except config.Error:
            pass
        try:
            handback.record_result(run_dir, current, log)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        state = current
    if not keep:
        # A checkout still there -- a live loop, or a git that said no -- keeps the
        # branch with it, and the record says kept: `from:` carries that committed
        # work into a relaunch the same way `--keep` does.  It says removed only where
        # git deleted the branch (`stop_checkout`).
        if worktrees.stop_checkout(state, log, run_dir=run_dir) is False:
            state["stop_kept"] = True
        try:
            # read back under the lock, onto this stop of this branch: the dict above
            # predates the kill by whole seconds
            with run_record.record(run_dir) as current:
                if (current.get("finished_at"), current.get("branch")) == (
                        state["finished_at"], state.get("branch")):
                    current.update({key: state[key] for key in ("stop_kept", "branch_removed")
                                    if key in state})
        except (OSError, ValueError, TypeError):
            pass
    try:
        from . import browser
        browser.close_owned(run=run_id)
    except (OSError, ValueError, TypeError):
        pass
    log(f"stopped {run_id}")
    return state


def stop_job(job_dir, keep, *, why, owner_check=False, only_if=None, say=print):
    """End a whole job: its launcher, then every task left unfinished recorded stopped and the
    job finished, then each run of it still going as `end` ends one, so status reads it ended
    and gc collects it as any finished job.  `why` and `owner_check` are `end`'s, the check
    made of the job's seat as well; `only_if` is judged of the receipt read under the lock, and
    False says it no longer held, so nothing was stopped.  `say` takes the lines the command prints.

    The launcher is ended under the job's lock, which every write of the receipt takes
    (`jobs.save_job`): it holds the receipt in memory and starts any task still queued, so it
    is gone before the stop is written, and nothing writes the receipt back after.  Its runs
    are `jobs.job_runs`.  A second stop ends whatever the first left going.
    """
    with run_record.recovery_lock(job_dir):
        job = jobs.read_job(job_dir)
        if not job or not isinstance(job.get("tasks"), list):
            raise config.Error(f"{job_dir.name}: cannot read {jobs.receipt_path(job_dir)}")
        if only_if and not only_if(job):
            return False
        if owner_check:
            config.check_stop_owner(job.get("seat"))
        stopped = bool(job.get("finished_at"))
        if stopped and all(task.get("state") != "stopped" for task in job["tasks"]):
            raise config.Error(f"{job_dir.name} is already finished; "
                               "only unfinished work can be stopped")
        log = run.note_in(job_dir / "log.txt")
        orch.stop_scope(job.get("scope"), log)
        try:
            # read after the scope stop, which may have ended the launcher and freed its pid
            launcher_alive = bool(run_record.process_active(job))
        except (TypeError, ValueError, AttributeError, OSError):
            launcher_alive = False  # an old receipt with no pid to check, as a resume reads it
        if launcher_alive:
            watch.kill_tree(job["pid"], log)
        if not stopped:
            for task in job["tasks"]:
                if task.get("state") not in jobs.JOB_TERMINAL:
                    task.update(state="stopped", finished_at=time.time(),
                                verdict_line=f"{task['name']}: stopped")
            job["finished_at"] = time.time()
            jobs.save_job(job_dir, job)
    for run_dir, state in jobs.job_runs(job_dir, job):
        if not state:
            # left as it is, as `cmd_stop` leaves one: a stop written over it loses what it held
            say(f"{run_dir.name}: cannot read {run_dir / 'run.json'}; left as it is")
        elif stoppable(state):
            try:
                state = end(run_dir, keep=keep, why=why, owner_check=owner_check)
            except run_record.Unreadable:
                say(f"{run_dir.name}: cannot read {run_dir / 'run.json'}; left as it is")
                continue
            if state:
                say(stop_line(run_dir.name, state))
    say(f"{job_dir.name} is already stopped" if stopped else f"stopped {job_dir.name}")
    return True


def cmd_stop(argv):
    """End a run deliberately: its record first, then its loop and its checkout.

    The record goes first -- `stopped`, committed under the lock -- so a scheduler
    that notices its dead child finds the stop already there and aborts instead of
    replacing it.  Then the loop and everything it started: its systemd scope where
    one exists, else its process tree by the run's pid and its `AK_PARENT_RUN`
    marker.  The run reads `stopped`, a final state that is never resumed, never
    handed back and never cards anyone.  The worktree and the local branch go with
    it unless `--keep` keeps them for a relaunch from the printed `from:` line.
    """
    keep = "--keep" in argv
    args = [arg for arg in argv if arg != "--keep"]
    if len(args) != 1 or Path(args[0]).name != args[0] or args[0] in (".", ".."):
        raise config.Error("usage: ak run stop ID [--keep]")
    run_id = args[0]
    if jobs.receipt_path(config.JOBS / run_id).exists():
        stop_job(config.JOBS / run_id, keep, why="stopped by the user", owner_check=True)
        return 0
    run_dir = config.RUNS / run_id
    if not (run_dir / "run.json").exists():
        raise config.Error(f"no such run: {run_id} (looked in {config.RUNS})")
    state = run_record.read_state(run_dir)
    if state is None:
        raise config.Error(f"{run_id}: cannot read {run_dir / 'run.json'}")
    config.check_stop_owner(state.get("launched_session") or state.get("session"))
    if state.get("state") == "stopped" and not stoppable(state):
        print(stop_line(run_id, state))
        return 0
    if not stoppable(state):
        raise config.Error(f"{run_id} is already {state.get('state')}; "
                           "only unfinished work can be stopped")
    log = run.note_in(run_dir / "log.txt")
    try:
        state = end(run_dir, keep=keep, why="stopped by the user", log=log, owner_check=True)
    except run_record.Unreadable:
        raise config.Error(f"{run_id}: cannot read {run_dir / 'run.json'}") from None
    if state is None:
        raise config.Error(f"{run_id} is already {(run_record.read_state(run_dir) or {}).get('state')}; "
                           "only unfinished work can be stopped")
    print(stop_line(run_id, state))
    return 0
