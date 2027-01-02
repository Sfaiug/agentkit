"""A run's worktree and local branch: whether they may go, and taking them."""

from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
import copy
import fcntl
import fnmatch
from functools import partial
import hashlib
import os
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import config, gitcall, handback, retention, transitions, worker
from . import record as run_record


_REFUSED = ContextVar("refused_checkouts")
_REMOVED = ContextVar("removed_merged_endings")


@contextmanager
def removal_pass():
    """A run ending, seat release or collection may try the same path several times.
    Refusals and completed merged endings last only through those steps."""
    refused = _REFUSED.get(set())
    token = _REFUSED.set(refused)
    removed = _REMOVED.set(_REMOVED.get([]))
    try:
        yield refused
    finally:
        _REMOVED.reset(removed)
        _REFUSED.reset(token)


def under_code(path):
    """Whether `path` is ~/code or inside it. Uncertain paths count as protected.

    A checkout under ~/code is the owner's, never a run's to delete. A path that
    cannot be resolved is treated the same way: guessing would be the deletion.
    """
    try:
        path = Path(path).resolve()
        code = config.CODE.resolve()
    except (OSError, RuntimeError, ValueError, TypeError):
        return True
    return path == code or code in path.parents


def pid_gone(state):
    """Whether this run's loop is gone, or this process is that loop and is finished.

    The collector must not take a checkout out from under a live loop. The loop
    itself, removing its own tree on the way out, is not that case: its pid is
    still this process because it has not exited yet.
    """
    if not isinstance(state, dict):
        return False
    if state.get("pid") == os.getpid():
        return True
    try:
        return not retention.writer_active(state)
    except (TypeError, ValueError, OSError):
        return False


def provably_final(state):
    """A run whose state is final and whose loop is gone. Nothing here is still using the tree."""
    return isinstance(state, dict) and state.get("state") in run_record.ENDED and pid_gone(state)


def merged_delivery(state):
    """Whether `state` records a confirmed merged pass whose checkout and local branch may go."""
    return (isinstance(state, dict) and state.get("state") == "pass"
            and state.get("merged") is True and not state.get("scratch"))


def tree_released(state, with_run=False):
    """Whether `drop_checkout` may take this run's tree: the run provably final, or, for the
    collection taking the run directory whole (`with_run`), its loop gone, the collector's own
    rule having proven the run old (an interrupted run nobody resumed for a month)."""
    return provably_final(state) or (with_run and pid_gone(state))


def disposable_workspace(directory, state):
    """This run's own checkout, and not ~/code, the repo itself, or a symlink.

    It has to be the registered worktree under `~/.agentkit/wt/<id>`. A scratch run's
    workspace never is: its files are the delivery, and they go with the run directory.
    """
    value = state.get("worktree") if isinstance(state, dict) else None
    if not isinstance(value, str) or not value:
        return False
    wt = Path(value)
    if under_code(wt) or wt.is_symlink() or not wt.exists():
        return False
    run_id = directory.name
    repo = state.get("repo")
    if not isinstance(repo, str) or not repo or Path(repo) == wt:
        return False
    return wt == config.WT / run_id and retention.safe(wt) and retention.safe(Path(repo))


def drop_local_branch(repo, branch, log, *, verify=None):
    """Delete the run's local `ak/` branch once nothing has it checked out.

    True only when git deleted it, the one proof the branch is gone.  None when there was
    nothing to delete: not an `ak/` branch, or a lookup that found none -- the branch already
    gone, which is the outcome the caller wanted, or a repo git could not read, which proves
    nothing.  The `ak/` prefix is the guard: the repo it lives in is the owner's checkout
    under ~/code, and the branch is the only thing that goes. False, with its WARN,
    when git kept the branch: a ref lock, a checkout elsewhere that holds it, or a
    git that never answered whether it is there.
    """
    from . import run
    if not isinstance(branch, str) or not branch.startswith("ak/"):
        return None
    env = gitcall.project_env(repo)
    try:
        tip = run.git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}",
                      check=False, env=env)
        if verify:
            verify(commit=tip or None)
        if not tip:
            return None
        code, out = run.git_out(repo, "branch", "-D", branch, env=env)
    except run.Stopped as exc:
        log(f"WARN could not delete branch {branch}: {exc}")
        return False
    if code != 0:
        log(f"WARN could not delete branch {branch}: {out}")
        return False
    return True


def resume_holds_tree(state, run_dir=None):
    """Whether a resume can still take this run, so its worktree stays for it.

    `ak run resume` refuses without the checkout; a hand-back that dropped the tree
    would break it, and the `continue:` line `ak run status` prints with it. This mirrors
    the resume's own gate -- recovery-pending work, a FAIL at its budget, an
    integration FAIL with or without a verdict -- so anything that cannot resume
    still drops as told. The seven-day clock still takes a held tree: the hold
    is time, not tenure.
    """
    if not isinstance(state, dict):
        return False
    try:
        return bool(transitions.needs_recovery(state) or transitions.failed_at_budget(state)
                    or (state.get("state") == "error" and state.get("own_pr_round_pending"))
                    or transitions.failed_in_integration(state, run_dir)
                    or transitions.judged_in_integration(state, run_dir))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def _drop_told(state, log, run_dir=None, told=None):
    """Drop the checkout once the seat has been told, unless something still needs it.

    A pass that did not merge still needs its tree for `ak run merge`, and a FAIL
    a resume can still take needs its tree for that resume. The local branch stays
    in any case: a run that never pushed holds its only copy there, and only a
    merged run or a deliberate stop says otherwise.

    Under the run's recovery or delivery lock the drop waits for its release: the repo's `cleanup:`
    line may ask `ak run status` about this run, which takes both. `told` is then the record as it
    was asked about, which the record has to match still, before the line and after it.
    """
    if not isinstance(state, dict):
        return
    snapshot = copy.deepcopy(state) if told is None else told
    # Even a completed ending must supersede an earlier request under the lock.
    if told is None and run_record.after_release(
            run_dir, partial(_drop_released, snapshot, log, run_dir)):
        return
    merged = merged_delivery(state)
    if merged or state.get("state") == "not_needed":
        removed = _REMOVED.get(None) if merged else None
        if removed and any(_same_ending(previous, state) for previous in removed):
            return
        # A successful drop can also mean Git could not read the branch tip.
        deleted = []
        dropped = drop_checkout(state, log, keep_branch=False, told=told, run_dir=run_dir,
                                on_deleted=deleted.append, keep_cleanup_work=True)
        if dropped is True and removed is not None and deleted == [snapshot.get("branch")]:
            removed.append(snapshot)
        return
    if state.get("state") in (*run_record.FAILED, "stopped"):
        if resume_holds_tree(state, run_dir) or state.get("checkout_kept"):
            return
        drop_checkout(state, log, told=told, run_dir=run_dir)


def _drop_released(told, log, run_dir):
    current = run_record.read_state(Path(run_dir))
    if current and _same_ending(told, current):
        _drop_told(current, log, run_dir, told)


def _same_ending(told, current):
    """Whether the record still is the ending `told` was: that attempt, its checkout, what is kept."""
    return (handback.same_attempt(told, current)
            and run_record.same_timestamp(told.get("started_at"), current.get("started_at"))
            and all(told.get(key) == current.get(key)
                    and type(told.get(key)) is type(current.get(key))
                    for key in ("process_identity", "run_id", "repo", "worktree", "branch",
                                "checkout_kept", "stop_kept", "state", "merged", "scratch")))


def _branch_stays(told, current, run_dir):
    """Whether the branch outlives the checkout a drop has run the `cleanup:` line in, or None when
    the checkout stays: its run moved on meanwhile, or its owner kept it.

    A stop without `--keep` found the checkout taken and left it to this drop, branch included.
    It ended the same attempt, so only what a stop writes may differ.
    """
    from . import stop
    stopped = (stop.stoppable(told) and current.get("state") == "stopped"
               and current.get("stop_kept") is False)
    if stopped:
        told = {**told, **{key: current.get(key) for key in ("state", "finished_at", "stop_kept")}}
    if not _same_ending(told, current) or not provably_final(current):
        return None
    if stopped or merged_delivery(current) or current.get("state") == "not_needed":
        return False
    return None if resume_holds_tree(current, run_dir) else True


def drop_checkout(state, log=None, keep_branch=None, with_run=False, told=None, run_dir=None, *,
                  only_if=None, automatic=False, on_deleted=None, keep_cleanup_work=False):
    """Remove a finished run's checkout, and the local branch with a merged run.

    A merged run's work is carried by the remote, so its branch goes with the
    checkout; anything else keeps the branch -- a run that never pushed holds
    its only copy there -- unless the caller is the deliberate stop that takes
    everything. Never a live loop, never ~/code.

    A scratch run's workspace under `~/.agentkit/work/<id>` is what it delivered:
    only the collection that takes its run directory takes it (`with_run`), never an
    ending, a hand-back or a seat's stop, however old the run. A `--no-worktree`
    run worked in the repo itself and is left there. True when nothing asked to go
    is left, like the stop it funnels through. Only a branch Git deleted in this
    call is reported to `on_deleted`.
    """
    log = log or (lambda _message: None)
    if not tree_released(state, with_run):
        return False
    if keep_branch is None:
        keep_branch = not merged_delivery(state)
    worktree = state.get("worktree")
    if not isinstance(worktree, str) or not worktree or under_code(worktree):
        return False
    wt = Path(worktree)
    if state.get("scratch"):
        run_id = state.get("run_id")
        if (isinstance(run_id, str) and wt == config.WORK / run_id and wt.is_dir()
                and not wt.is_symlink() and retention.safe(wt) and with_run):
            shutil.rmtree(wt)
            return True
        return False
    return stop_checkout(state, log, keep_branch=keep_branch, told=told, run_dir=run_dir,
                         only_if=only_if, automatic=automatic, on_deleted=on_deleted, keep_cleanup_work=keep_cleanup_work)


def settle_run(state, run_dir, log=None):
    """The ending's housekeeping: its tabs close, and a delivered checkout goes.

    A merged run loses the checkout in this step, and its branch with it; a
    scratch run keeps its workspace, which is the delivery. A failed, blocked,
    stopped or error run loses the checkout once the seat has been told --
    unless a resume can still take it, or its work could not reach its branch
    (`checkout_kept`), which holds the checkout for the seven-day clock --
    and keeps its branch, the only copy a run that never
    pushed has. The run directory stays either way: `result.md` is what is read
    afterwards. Logs are left for the collector to gzip; readers of a run that
    just finished still have `log.txt`.
    """
    from . import browser
    log = log or (lambda _message: None)
    if not provably_final(state):
        return
    run_id = state.get("run_id") or Path(run_dir).name
    try:
        browser.close_owned(run=run_id)
    except (OSError, ValueError, TypeError):
        pass
    if (merged_delivery(state) or state.get("state") == "not_needed"
            or handback.already_handed_back(state)):
        _drop_told(state, log, run_dir)


def checkout_removable(state):
    """Whether a stop without `--keep` takes this run's checkout and branch with it.

    One decider for the removal and for the line that reports it: scratch keeps its
    files as the deliverable, a `--no-worktree` run worked in the repo itself, and a
    run that never got a worktree has nothing to take.  Anything else is the run's
    own checkout on its own branch.
    """
    if state.get("scratch") or not state.get("repo") or not state.get("worktree"):
        return False
    return Path(state["worktree"]) != Path(state["repo"])


def drop_unrecorded_checkout(repo, wt, branch, log):
    """Remove a checkout that never reached its record: the abort path's cleanup.

    A stop that lands after the worktree is cut but before its paths are saved
    removes nothing for lack of paths, and the launch's own save then aborts on
    the guard.  The worktree and branch it just made go here instead of orphaning
    a checkout nobody names.  Best effort, like the stop's own removal.
    """
    return _stop_checkout({"repo": str(repo), "worktree": str(wt), "branch": branch}, log,
                          recorded=False)


CLEANUP_LIMIT = 600


def _dir_identity(path, held, flags=0):
    # Holding the directories prevents inode reuse during cleanup.
    fd = os.open(path, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | flags)
    held.callback(os.close, fd)
    info = os.fstat(fd)
    return info.st_dev, info.st_ino


def _checkout_entry(wt, held):
    """The directory, git private dir, and raw HEAD bytes without spawning git. None if uncertain."""
    dot = wt / ".git"
    try:
        try:
            private_dir = retention.git_pointer(wt, dot.read_bytes()) if dot.is_file() else dot
            head = (private_dir / "HEAD").read_bytes()
            with suppress(FileNotFoundError):
                head += (private_dir / "reftable" / "tables.list").read_bytes()
            checkout = _dir_identity(private_dir, held), head
        except FileNotFoundError:
            checkout = None    # a plain directory or a pruned registration
        try:
            return _dir_identity(wt, held, os.O_NOFOLLOW), checkout
        except FileNotFoundError:
            return ()
    except (OSError, ValueError):
        return None


def _checkout(wt, held):
    """The directory, registration and branch. None if uncertain, () if gone."""
    dot = wt / ".git"
    try:
        try:
            private = _dir_identity(
                retention.git_pointer(wt, dot.read_bytes()) if dot.is_file() else dot, held)
        except FileNotFoundError:
            checkout = None    # a plain directory or a pruned registration
        else:
            env = gitcall.project_env(wt)
            common = _dir_identity(gitcall.common_dir(wt, env), held)
            # Detached HEAD is a successful empty answer. No error code proves it.
            branch = gitcall.git(wt, "branch", "--show-current", env=env, decode=bytes)
            checkout = private, common, branch
        try:
            return _dir_identity(wt, held, os.O_NOFOLLOW), checkout
        except FileNotFoundError:
            return ()
    except (OSError, ValueError, config.Error):
        return None


def run_repo_cleanup(wt, run_dir, ended=lambda: None, check=None):
    """A repository's declared `cleanup:` line, once, in the checkout before it goes.

    A repository already names its suite (`tests:`) and its switches (`features:`)
    in its AGENTS.md front matter; `cleanup:` names the shell line that undoes what
    its tools made outside the checkout -- a database, a cluster -- which no removal
    of the checkout itself can reach.  Every path that takes a run's checkout calls
    this first: a merge, `ak run stop`, `ak run clean`, and the collector.

    The line runs once -- `cleanup.log` going up is the mark, claimed atomically, so
    a removal that is retried never re-runs it -- with a ten-minute limit, its output
    beside the run's own log.  It is over when all it started is, found by the mark in
    their environment (`_line_mark`), so nothing writes to a checkout that is going;
    what outlives the limit is ended.  It gets the repo's secrets (~/.agentkit/env/<repo>.env)
    as the run's commands did, but only its own environment does: a stop, a sweep or
    the collector may be no run loop at all, and may clean several repositories.
    The command's success or failure never decides removal. Return False if we
    cannot verify that what remains is the checkout the command started in.
    `ended` is called between the line's end and that look, for a lock the line must not
    meet: waiting for it after the look would leave time for another checkout to come.
    """
    from . import run
    wt, run_dir = Path(wt), Path(run_dir)
    if not wt.is_dir():
        return
    log_path = run_dir / "cleanup.log"
    try:
        log_path.lstat()
        return
    except FileNotFoundError:
        pass
    cmd = gitcall.declared(wt, "cleanup", strict=True)
    if not cmd:
        return
    with ExitStack() as held:
        # Hold the checkout's directory and registration before waiting for `recovery_lock`,
        # so a replacement or branch switch during that wait is caught before claiming `cleanup.log`.
        initial = _checkout_entry(wt, held)
        # Verify the run record under its recovery lock and read project env before claiming
        # `cleanup.log`, then release the lock so the cleanup line can ask `ak run status`.
        with run_record.recovery_lock(run_dir):
            with ExitStack() as probe:
                if initial is None or _checkout_entry(wt, probe) != initial:
                    return False
            before = _checkout(wt, held)
            state = run_record.read_state(run_dir)
            if not isinstance(state, dict):
                raise run_record.Unreadable("run.json cannot be read")
            repo = run_record.text(state, "repo")
            if not repo:
                raise ValueError("run.json has no repo")
            if check is not None:
                check(state)
            env = os.environ.copy()
            # Let each git find its checkout, including a git -C elsewhere.
            for key in gitcall.project_env(wt):
                env.pop(key, None)
            env_error = None
            try:
                project = run._run_repo_env(repo) if state.get("review_pr") else config.repo_env(repo)
                caller = gitcall.match_pr_controls(state)
                if caller is not None:
                    gitcall.apply_pr_env(env, caller, project)
                else:
                    env.update(project)
            except config.Error as exc:
                if isinstance(exc.__cause__, OSError):
                    raise exc.__cause__
                env_error = exc
            except UnicodeDecodeError as exc:
                env_error = exc
            with ExitStack() as probe:
                if _checkout_entry(wt, probe) != initial:
                    return False
            try:
                fh = log_path.open("x")
            except FileExistsError:
                return False            # another removal claimed it meanwhile
        _run_cleanup_line(wt, run_dir, cmd, fh, env, env_error)
        ended()
        after = _checkout(wt, held)
        return after == () or (before is not None and before == after)


def _line_mark(wt):
    """What all a `cleanup:` line starts carries, however far it detaches (`worker.run_pids`): its
    checkout, never its run or below it, as an ended run is swept while a removal runs the line."""
    return str(wt)


def _run_cleanup_line(wt, run_dir, cmd, fh, env, env_error=None):
    from . import run
    mark, until = _line_mark(wt), time.monotonic() + CLEANUP_LIMIT
    try:
        with fh:
            fh.write(f"$ {cmd}\n")
            fh.flush()
            try:
                if env_error is not None:
                    raise env_error
                env[worker.RUN_MARKER] = mark
                proc = subprocess.run(["bash", "-c", cmd], cwd=str(wt), stdout=fh,
                                      stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                      timeout=CLEANUP_LIMIT, env=env)
                # One look can miss a child: loading its program it shows no mark, for 3 ms at most
                # as measured, and one started during the look is not in it.  So two in a row.
                empty = 0
                while empty < 2:
                    time.sleep(0.1)
                    empty = 0 if worker.marked_pids(mark) else empty + 1
                    if not empty and time.monotonic() > until:
                        raise subprocess.TimeoutExpired(cmd, CLEANUP_LIMIT)
            except subprocess.TimeoutExpired:
                outcome = f"timed out after {CLEANUP_LIMIT // 60} minutes"
                fh.write(f"[{outcome}]\n")
            except (OSError, ValueError, subprocess.SubprocessError, config.Error) as exc:
                outcome = f"could not run: {exc}"
                fh.write(f"[{outcome}]\n")
            else:
                outcome = f"exited {proc.returncode}"
        run.note_in(Path(run_dir) / "log.txt")(f"repo cleanup: {cmd} {outcome} (see cleanup.log)")
    except Exception:
        return                          # a cleanup never stops a removal, whatever it meets
    finally:
        worker.kill_marked(mark)


def _restore_cleaned(wt, run_dir, artifacts, env):
    """Bring back the branch's files the `cleanup:` line deleted, `git rm` included: that is no
    change of the run's. `cleanup.log` says the line ran, even in a removal cut short;
    `cleanup.restored` that they are back, so what a run going on here deletes later is its own."""
    done = run_dir / "cleanup.restored"
    if done.exists() or not (run_dir / "cleanup.log").exists():
        return
    gitcall._edit_index(wt, "reset", "-q", env=env, paths=gitcall._diff_paths(
        wt, "--cached", "--diff-filter=D", "HEAD", env=env, check=True))
    # Never forced: what the line wrote where a file was stays. It fails for a file that is there
    # too, so what is still missing decides, not its exit code.
    gitcall.git_out(wt, "checkout-index", "--all", "--quiet", env=env)
    missing = gitcall._diff_paths(wt, "--diff-filter=D", env=env, check=True)
    artifacts = gitcall.artifact_paths(artifacts, missing)
    lost = [path for path in missing
            if path not in artifacts and not gitcall.leftover_junk(wt, path)]
    if lost:
        raise config.Error(f"git could not bring back {gitcall.shown(', '.join(lost[:3]))}, "
                           "which the cleanup deleted")
    done.touch()


def _owner(state, wt, run_dir):
    """The receipt we read and any run named by the checkout must agree, even through a link."""
    if run_dir is not None:
        run_dir = Path(run_dir)
    run_id = state.get("run_id")
    if run_id not in (None, ""):
        if (not isinstance(run_id, str) or Path(run_id).name != run_id or run_id == ".."
                or run_dir is not None and run_dir.name != run_id):
            raise ValueError(f"invalid run id {run_id!r}")
        if run_dir is None:
            run_dir = config.RUNS / run_id
    if run_dir is not None and run_dir.is_symlink():
        raise ValueError(f"linked run directory {run_dir}")
    root = config.WT.resolve()
    names = {path.name for path in (wt, wt.resolve())
             if path.parent.resolve() == root and path.name not in ("", "..")}
    if run_id:
        names.add(run_id)
    for name in names:
        directory = config.RUNS / name
        try:
            mode = directory.lstat().st_mode
        except FileNotFoundError:
            continue
        if (not stat.S_ISDIR(mode) or (run_id and name != run_id)
                or (run_dir is not None and directory != run_dir)):
            raise ValueError(f"conflicting run directory {directory}")
        run_dir = directory
    return run_dir


def _check_preservation(state, current, wt, *, need_branch=True):
    if not isinstance(current, dict):
        raise ValueError("its run changed or cannot be verified")
    keys = ("worktree", "branch", "repo") if need_branch else ("worktree", "repo")
    # A parked interrupted run may still carry `slot_waiting` or `launch_pending` from its
    # dead attempt; a new launch changing them or the run's state still stays out.
    flags_ok = all(
        (current.get(key) is None or current.get(key) is False)
        or (current.get("state") == "interrupted"
            and state.get(key) == current.get(key)
            and current.get("launch_started_at") == state.get("launch_started_at")
            and current.get("launch_owner") == state.get("launch_owner"))
        for key in ("launch_pending", "slot_waiting"))
    if not (_same_ending(state, current)
            and current.get("state") in (*run_record.ENDED, *run_record.GOING, "interrupted")
            and current["state"] not in run_record.ACTIVE and pid_gone(current)
            and flags_ok
            and all(run_record.text(current, key) for key in keys)
            and Path(current["worktree"]) == wt):
        raise ValueError("its run changed or cannot be verified")


def _claim(held, run_dir, *, wait=False):
    if run_dir.is_symlink():
        raise ValueError(f"linked run directory {run_dir}")
    if not wait:
        held.enter_context(run_record.recovery_lock(run_dir, wait=False))
    return held.enter_context(run_record.record(run_dir))


def _preserving(held, state, wt, run_dir=None):
    run_dir = _owner(state, wt, run_dir)
    if run_dir is not None:
        current = _claim(held, run_dir)
        _check_preservation(state, current, wt)
        return current


def preserve_checkout(state, wt, log, *, current=...):
    """Save the work or hold the tree. A removal already claimed its receipt, or found none."""
    if current is not ...:
        return _save_checkout(state, wt, log, current)
    wt = Path(wt)
    try:
        with ExitStack() as held:
            current = _preserving(held, state, wt)
            return _save_checkout(state, wt, log, current)
    except (OSError, RuntimeError, ValueError) as exc:
        return _refuse(state, wt, log, exc)


def _read_regular(path):
    # Git locks a symlink's target, not the link path itself.
    with suppress(FileNotFoundError), config.open_regular(path, nofollow=True) as file:
        return os.fstat(file.fileno()).st_mtime_ns, file.read()


def _selected_tree(wt, parent, paths, staged, index):
    # Even literal pathspecs match descendants. Overlay only the exact entries and modes.
    entries = gitcall._listing(wt, "ls-files", "--stage", "-z", check=True, env=staged)
    remove = (f"0 {'0' * len(parent)}\t{path}\0" for path in paths)
    add = (entry + "\0" for entry in entries.split("\0") if entry.partition("\t")[2] in paths)
    gitcall.git(wt, "read-tree", parent, env=index)
    gitcall.git(wt, "update-index", "-z", "--index-info", env=index,
                decode=bytes, data=os.fsencode("".join(remove) + "".join(add)))
    tree = gitcall.git(wt, "write-tree", env=index)
    changed = set(gitcall._diff_paths(wt, parent, tree, env=index, check=True))
    if not changed or not changed <= paths:
        raise config.Error("commit has no changes or touches an excluded path")
    return tree


def _release(lock, token):
    # After the rename, another writer's lock may be here.
    with suppress(FileNotFoundError):
        if os.path.samestat(lock.lstat(), token.lstat()):
            lock.unlink()


def _save_work(state, wt, current, held):
    from . import gc
    repo, ref = state["repo"], f"refs/heads/{state['branch']}"
    artifacts = state.get("artifacts", ())
    # A private split index could expire the shared file backing the worker's index.
    params = (f"'core.hooksPath={os.devnull}' 'core.splitIndex=false' "
              "'advice.sparseIndexExpanded=false'")
    repo_env = {**gitcall.project_env(repo), "GIT_CONFIG_PARAMETERS": params}
    if inherited := os.environ.get("GIT_CONFIG_PARAMETERS"):
        params = f"{inherited} {params}"
    env = {**gitcall.base_env(wt), "GIT_CONFIG_PARAMETERS": params,
           "GIT_WORK_TREE": str(wt.absolute())}
    common = gitcall.common_dir(wt, env)

    def checkout():
        identity = _checkout(wt, held)
        if (not identity or not identity[1] or gitcall.in_progress(wt, *gitcall.STOPS)
                or gitcall.git(wt, "symbolic-ref", "--quiet", "HEAD", env=env) != ref):
            raise config.Error(f"the checkout is off {ref} or a git operation is unfinished")
        if not common.samefile(gitcall.common_dir(repo, repo_env)):
            raise config.Error(f"the branch in {repo} does not hold the checkout's commit")
        return identity

    before = checkout()
    if current is not None:
        # Undoing the cleanup's deletions stands whether or not the save then succeeds.
        _restore_cleaned(wt, current.run_dir, artifacts, env)
    own = gitcall.git_dir(wt, env)
    source, head = own / "index", own / "HEAD"
    original_head, original = _read_regular(head), _read_regular(source)
    parent = gitcall.git(wt, "rev-parse", "--verify", "HEAD", env=env)
    if inner := gc.inner_repository(wt, own):
        raise config.Error(inner)
    tmp = Path(held.enter_context(tempfile.TemporaryDirectory(dir=own)))
    prepared = tmp / "staged"
    staged = {**env, "GIT_INDEX_FILE": str(prepared)}
    if original is None:
        gitcall.git(wt, "read-tree", "--empty", env=staged)
    else:
        # Git rechecks same-size edits whose timestamp coincides with the index's.
        stamp, data = original
        prepared.write_bytes(data)
        os.utime(prepared, ns=(stamp, stamp))
        if prepared.stat().st_mtime_ns != stamp:
            raise config.Error("could not preserve the index timestamp")
    paths, junk, displaced = gitcall._sort_dirty(wt, artifacts, staged, check=True, rev=parent)
    gitcall.refuse_mixed_staged(wt, artifacts, staged, rev=parent)
    target = parent
    if paths:
        gitcall.add_paths(wt, paths, env=staged)
        index = {**env, "GIT_INDEX_FILE": str(tmp / "commit")}
        tree = _selected_tree(wt, parent, {*paths, *displaced}, staged, index)
        title = state.get("title") or "Save run work"
        target = gitcall.git(wt, "commit-tree", tree, "-p", parent, "-m", title, env=index)
        paths, junk, _ = gitcall._sort_dirty(wt, artifacts, staged, check=True, rev=target)
    cached = gitcall._diff_paths(wt, "--cached", target, env=staged, check=True)
    artifacts = gitcall.artifact_paths(artifacts, cached)
    if paths or any(path not in junk and path not in artifacts
                    and not gitcall.leftover_junk(wt, path) for path in cached):
        raise config.Error("uncommitted work remains")

    # A detached HEAD lets update-ref run while we hold the checkout's HEAD.lock.
    token = tmp / "HEAD"
    token.write_text(parent + "\n")
    (tmp / "commondir").write_bytes(os.fsencode(common) + b"\n")
    # Blocking can itself raise a pending KeyboardInterrupt. Git inherits the mask.
    stops = {signal.SIGHUP, signal.SIGINT, signal.SIGTERM}
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    held.callback(signal.pthread_sigmask, signal.SIG_SETMASK, previous)
    signal.pthread_sigmask(signal.SIG_BLOCK, stops)
    # Python runs other threads' handlers on the main thread. Queue the stop there until release.
    if threading.current_thread() is threading.main_thread():
        for sig in stops:
            held.callback(signal.signal, sig, signal.getsignal(sig))
            signal.signal(sig, lambda number, _: signal.raise_signal(number))
    index_lock = source.with_suffix(".lock")
    for lock, private in ((index_lock, prepared), (head.with_suffix(".lock"), token)):
        os.link(private, lock)
        held.callback(_release, lock, private)
    if _read_regular(source) != original or _read_regular(head) != original_head or checkout() != before:
        raise config.Error("the checkout or index changed while saving its work")
    if target != parent:
        gitcall.git(wt, "update-ref", ref, target, parent, env={**env, "GIT_DIR": str(tmp)})
        index_lock.replace(source)
    elif gitcall.git(repo, "rev-parse", "--verify", ref, env=repo_env) != parent:
        raise config.Error(f"the branch in {repo} does not hold the checkout's commit")


def _save_checkout(state, wt, log, current):
    branch = state.get("branch")
    try:
        with ExitStack() as held:
            _save_work(state, wt, current, held)
    except (config.Error, OSError) as exc:
        if current is not None:
            _check_preservation(state, run_record.read_state(current.run_dir), wt)
            current["checkout_kept"] = True
        state["checkout_kept"] = True
        log(gitcall.shown(f"WARN left worktree {wt}: could not save its work on {branch}: {exc}"))
        return False
    return True


def tree_missing(tree):
    try:
        tree.lstat()
    except FileNotFoundError:
        return True
    return False


def stop_checkout(state, log, keep_branch=False, told=None, run_dir=None, *,
                  missing_only=False, only_if=None, automatic=False, on_deleted=None, keep_cleanup_work=False):
    """Remove a run's worktree, and its local branch unless kept: the one way a checkout goes.

    A kept branch takes the checkout's committable work first, without repository hooks;
    a checkout whose work cannot reach that branch stays. The repo's `cleanup:` line runs
    while the checkout is still there, and what it wrote is saved the same way. After
    `git worktree remove --force`, only an unregistered directory under ~/.agentkit/wt
    with its gitfile still there goes by hand. The branch goes last.
    A branch already gone is not a failure worth warning about.
    A loop that is still alive, and anything under ~/code, is not this run's to
    delete.  `ak run stop`, `ak run clean`, an ending and the collector all come here.

    True when nothing asked to go is left: the worktree is gone and the branch is
    gone or kept on purpose.  Anything still on disk -- a live loop, a checkout
    under ~/code, a git that said no -- is a False the caller reports honestly.
    None refuses a checkout another removal has, by the lock on its directory, and a possible
    replacement during cleanup, even to a fallback removal.
    A branch git deleted here is named by `state`'s `branch_removed`: git's word, which a
    stop reports, where a seat's release marks only True (`stop.release_session`).
    Once the line is over the run's receipt is held, and decides whether the checkout and its
    branch still go. `told` is the ending a drop that waited for that receipt was asked about
    (`_drop_told`).

    With `missing_only`, finish interrupted cleanup and retire the registration and branch
    without removing a tree that returns under the same name. Automatic collection
    only releases the commit proven while it held the checkout.
    """
    return _stop_checkout(state, log, keep_branch=keep_branch, told=told, run_dir=run_dir,
                          missing_only=missing_only, only_if=only_if, recorded=True,
                          automatic=automatic, on_deleted=on_deleted, keep_cleanup_work=keep_cleanup_work)


def _stop_checkout(state, log, keep_branch=False, told=None, run_dir=None, *,
                   missing_only=False, only_if=None, recorded=True,
                   automatic=False, on_deleted=None, keep_cleanup_work=False):
    if missing_only:
        wt = Path(state["worktree"])
        try:
            if not tree_missing(wt):
                return _refuse(state, wt, log, "it returned during cleanup", run_dir)
        except OSError as exc:
            return _refuse(state, wt, log, exc, run_dir)
    if not checkout_removable(state):
        return True
    wt = Path(state["worktree"])
    refused = _REFUSED.get(None)
    if refused is not None and wt in refused:
        return None
    if under_code(wt):
        log(f"WARN left worktree {wt}: it is under {config.CODE}")
        return False
    if not pid_gone(state):
        log(f"WARN left worktree {wt}: the run is still going")
        return False
    with ExitStack() as held:
        try:
            try:
                own = os.open(wt, os.O_RDONLY | os.O_DIRECTORY)
            except FileNotFoundError:
                if not tree_missing(wt):
                    return _refuse(state, wt, log, "could not confirm it was missing", run_dir)
                locked = None
            else:
                held.callback(os.close, own)
                if missing_only:
                    return _refuse(state, wt, log, "it returned during cleanup", run_dir)
                try:
                    fcntl.flock(own, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return _refuse(state, wt, log, "another removal of it is still going", run_dir)
                # Without a pointer even running the folder's cleanup line is unsafe.
                os.lstat(".git", dir_fd=own)
                locked = os.fstat(own)
            if not recorded:
                return _take_checkout(state, wt, log, keep_branch,
                                      locked=locked, only_if=only_if,
                                      automatic=automatic)
            run_dir = _owner(state, wt, run_dir)
            if not run_dir:
                return _refuse(state, wt, log, "its run cannot be verified")
            return _remove_checkout(state, wt, log, keep_branch, told, run_dir,
                                    locked=locked, only_if=only_if,
                                    automatic=automatic, on_deleted=on_deleted, keep_cleanup_work=keep_cleanup_work)
        except (OSError, RuntimeError, ValueError, config.Error) as exc:
            return _refuse(state, wt, log, exc, run_dir)


def refuse(*paths):
    """Mark `paths` refused for the active `removal_pass`, if any."""
    refused = _REFUSED.get(None)
    if refused is not None:
        refused.update(Path(path) for path in paths if path is not None)


def _refuse(state, wt, log, why, run_dir=None):
    """None, and the checkout and its run's record stay for the rest of the pass (`removal_pass`)."""
    run_id = state.get("run_id")
    refuse(wt, run_dir, config.RUNS / run_id if isinstance(run_id, str) and run_id else None)
    # An OSError here would send the collector into its fallback removal.
    with suppress(OSError):
        log(f"WARN left worktree {wt}: {why}")


def _remove_checkout(state, wt, log, keep_branch, told, run_dir,
                     *, locked, only_if=None, automatic=False, on_deleted=None, keep_cleanup_work=False):
    """Hold the checkout throughout, but let the project's command ask for its run's status."""
    before = None

    def verify(current):
        nonlocal before
        if told or not _same_ending(state, current):
            if (_branch_stays(told or state, current, run_dir) is None
                    or not run_record.text(current, "worktree")
                    or Path(current["worktree"]) != wt):
                raise ValueError("its run changed or cannot be verified")
        else:
            _check_preservation(state, current, wt, need_branch=keep_branch)
        if (keep_cleanup_work and not keep_branch
                and (merged_delivery(current) or current.get("state") == "not_needed")):
            artifacts = current.get("artifacts", ())
            gitcall.refuse_undone_deletions(wt, artifacts)
            gitcall.refuse_mixed_staged(wt, artifacts)
            with suppress(OSError, ValueError, config.Error):
                before = _cleanup_snapshot(current, wt)

    if keep_branch:
        with ExitStack() as held:
            current = _claim(held, run_dir)
            _check_preservation(state, current, wt)
            if (run_dir / "cleanup.log").exists():
                worker.kill_marked(_line_mark(wt))     # the ak that ran it can have been killed
            if locked and wt.exists() and not preserve_checkout(state, wt, log, current=current):
                return False

    with ExitStack() as receipt:
        current = None

        def settle():
            nonlocal current
            current = _claim(receipt, run_dir, wait=not keep_branch)

        cleaned = run_repo_cleanup(wt, run_dir, settle, verify) if locked else None
        if cleaned is False:
            return _refuse(state, wt, log,
                           "could not confirm the same checkout and branch after cleanup", run_dir)
        if current is None:     # no cleanup line to call settle
            settle()
        def work_proof(record_state):
            # Require proof before removing an existing merged or not_needed checkout even without
            # a project cleanup command; keep explicit cancellation (stopped) and missing checkouts
            # that never ran cleanup on their existing paths.
            if not (keep_cleanup_work and not keep_branch
                    and (merged_delivery(record_state) or record_state.get("state") == "not_needed")):
                return False, False
            after_cleanup = bool(cleaned) or not tree_missing(run_dir / "cleanup.log")
            return bool(locked) or after_cleanup, after_cleanup

        if told or not _same_ending(state, current):
            keep_branch = _branch_stays(told or state, current, run_dir)
            if keep_branch is None:
                return _refuse(state, wt, log, "its run was kept or moved on during cleanup", run_dir)
            if not keep_branch:
                if not cleaned and (run_dir / "cleanup.log").exists():
                    worker.kill_marked(_line_mark(wt))
                keep_work, after_cleanup = work_proof(current)
                removed = _take_checkout(current, wt, log, keep_branch, locked=locked,
                                         only_if=only_if, receipt=current, automatic=automatic,
                                         on_deleted=on_deleted, keep_cleanup_work=keep_work,
                                         cleanup_before=before, after_cleanup=after_cleanup)
                if "branch_removed" in current:
                    state["branch_removed"] = current["branch_removed"]
                return removed
        _check_preservation(state, current, wt, need_branch=keep_branch)
        if not keep_branch and not cleaned and (run_dir / "cleanup.log").exists():
            worker.kill_marked(_line_mark(wt))
        if keep_branch and cleaned and wt.exists() and not preserve_checkout(state, wt, log, current=current):
            return False
        keep_work, after_cleanup = work_proof(current)
        return _take_checkout(state, wt, log, keep_branch, locked=locked, only_if=only_if,
                              receipt=current, automatic=automatic, on_deleted=on_deleted,
                              keep_cleanup_work=keep_work, cleanup_before=before,
                              after_cleanup=after_cleanup)


def _git_path(path):
    with config.open_regular(path, nofollow=True) as file:
        data = file.read(gitcall.METADATA_CAP + 1)
    if len(data) > gitcall.METADATA_CAP or b"\0" in data:
        raise ValueError(f"invalid Git path in {path}")
    return data


def _backlinks(common):
    # Git's worktree listing silently skips registrations it cannot read.
    folder = common / "worktrees"
    if tree_missing(folder):
        return {}
    if not retention.safe(folder):
        raise ValueError(f"unsafe worktree directory {folder}")
    links = {}
    for admin in folder.iterdir():
        path = admin / "gitdir"
        if not retention.safe(admin):
            raise ValueError(f"unsafe registration {admin}")
        links[path] = retention.fingerprint(path)
    return links


def _matches_delivery(receipt, wt, observed, env):
    # With the private index gone, only the delivered commit can account for
    # every entry. Even ignored files and empty extra directories veto removal.
    repo, branch = receipt["repo"], run_record.text(receipt, "branch")
    delivered = retention.delivered_commit(receipt)
    env = {**env, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"}
    if (not delivered or not branch or not branch.startswith("ak/")
            or gitcall.ref_tip(repo, f"refs/heads/{branch}", env=env) != delivered):
        return False
    listing = gitcall._listing(repo, "ls-tree", "-r", "-t", "-l", "-z", "--full-tree",
                               delivered, env=env, check=True)
    paths = {str(path.relative_to(wt)): path for path in observed if path != wt}
    del paths[".git"]
    for entry in listing.split("\0"):
        if not entry:
            continue
        header, name = entry.split("\t", 1)
        mode, kind, oid, size = header.split()
        path = paths.pop(name, None)
        if path is None:
            return False
        info = observed[path]
        if stat.S_ISDIR(info.st_mode):
            if kind != "tree":
                return False
            continue
        if (kind != "blob" or size != str(info.st_size)
                or not retention.matches_blob(path, info, int(mode, 8), bytes.fromhex(oid))):
            return False
    return not paths


def _unregistered(dot, locked, verify_repo, check_activity, receipt, env):
    from . import gc
    wt = dot.parent
    if (receipt is None or wt.parent != config.WT or wt.name != receipt.get("run_id")
            or not retention.safe(dot)):
        return None
    common = verify_repo()
    target = common / "worktrees" / wt.name
    # ENOENT on a missing parent proves nothing about an arbitrary gitfile.
    if _git_path(dot) != b"gitdir: " + os.fsencode(target) + b"\n" or not tree_missing(target):
        return None
    links = _backlinks(common)
    folders = []
    for path in links:
        back = _git_path(path).rstrip(b"\r\n")
        if not back.endswith(b"/.git"):
            raise ValueError(f"invalid backlink in {path}")
        folders.append((path.parent / os.fsdecode(back)).parent)

    observed = gc._observe_checkout(wt)
    if (not observed or not os.path.samestat(locked, observed[wt])
            or not _matches_delivery(receipt, wt, observed, env)):
        return None
    check_activity()
    verify_repo()
    # A sibling read or process scan can outlast a repair. Even an unchanged
    # backlink may now reach the locked folder through a different alias.
    if _backlinks(common) != links or not tree_missing(target):
        return None
    for folder in folders:
        # Stat the folder, not its .git: a closed sibling can still be ruled out.
        with suppress(FileNotFoundError):
            if os.path.samestat(locked, folder.stat()):
                return None
    return observed


class _BranchMoved(ValueError):
    """The checkout went, but its branch now holds another commit."""


def _junk_path(path):
    parts = () if path.endswith("/") else path.split("/")
    return bool(parts) and any(any(fnmatch.fnmatch(p + "/", pat) for p in parts[:-1])
                               if pat.endswith("/") else fnmatch.fnmatch(parts[-1], pat)
                               for pat in gitcall.JUNK)


def _expected_commit(state, repo, env):
    expected = retention.delivered_commit(state) or (
        run_record.text(state, "base_sha") if state.get("state") == "not_needed" else None)
    if expected:
        return expected
    target = run_record.text(state, "target") or run_record.text(state, "base") or "main"
    ref = target if target.startswith("refs/") else (
        f"refs/remotes/{target}" if target.startswith("origin/") else f"refs/heads/{target}")
    return gitcall.git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}", env=env)


def _file_digest(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise ValueError(f"{gitcall.shown(str(path))} changed while reading")
        return hashlib.file_digest(fh, "sha256").digest()


def _snapshot_files(root, *, skip_top=(), skip_leaf=(), recent_after=None):
    """Map relative paths of non-directory entries under `root` to (fingerprint, extra)."""
    entries, stack = {}, [""]
    while stack:
        rel = stack.pop()
        with os.scandir(root / rel if rel else root) as found:
            for entry in found:
                if not rel and entry.name in skip_top:
                    continue
                path = f"{rel}/{entry.name}" if rel else entry.name
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    stack.append(path)
                    continue
                if entry.name in skip_leaf and not ({"refs", "logs", "objects"} & set(rel.split("/"))):
                    continue
                extra = (os.readlink(entry.path) if stat.S_ISLNK(info.st_mode) else
                         _file_digest(entry.path) if (stat.S_ISREG(info.st_mode)
                         and recent_after is not None and info.st_mtime_ns >= recent_after) else None)
                fp = (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns)
                entries[path] = (fp, extra)
    return entries


def _diff_snapshots(root, before, after, *, allow_junk=False, skip=()):
    for path, (fp, extra) in after.items():
        if path in skip or (allow_junk and not stat.S_ISLNK(fp[2]) and _junk_path(path)):
            continue
        old = before.get(path)
        if (old is None or fp != old[0] or (isinstance(old[1], str) and extra != old[1])
                or (isinstance(old[1], bytes) and _file_digest(root / path) != old[1])):
            return path
    return None


def _cleanup_env(state, wt):
    repo, branch = state.get("repo"), run_record.text(state, "branch")
    if not isinstance(repo, str) or not repo or not branch:
        raise ValueError("cannot verify checkout")
    params = (f"'core.hooksPath={os.devnull}' 'core.splitIndex=false' "
              "'core.fsmonitor=false' 'advice.sparseIndexExpanded=false'")
    if inherited := os.environ.get("GIT_CONFIG_PARAMETERS"):
        params = f"{inherited} {params}"
    extra = {"GIT_CONFIG_PARAMETERS": params, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"}
    return (repo, branch, {**gitcall.project_env(repo), **extra},
            {**gitcall.base_env(wt), **extra, "GIT_WORK_TREE": str(wt.absolute())})


def _index_copy(own, wt_env, held):
    """Copy `own/index` into a temp directory so proof queries never rewrite Git's index."""
    original = _read_regular(own / "index")
    if original is None:
        raise ValueError("the checkout index is missing")
    copy_path = Path(held.enter_context(tempfile.TemporaryDirectory())) / "index"
    stamp, data = original
    copy_path.write_bytes(data)
    os.utime(copy_path, ns=(stamp, stamp))
    return original, {**wt_env, "GIT_INDEX_FILE": str(copy_path)}


def _cleanup_snapshot(state, wt):
    _, _, _, wt_env = _cleanup_env(state, wt)
    mods = gitcall.git_dir(wt, wt_env) / "modules"
    recent = time.time_ns() - 1_000_000_000
    return (_snapshot_files(wt, skip_top=(".git",), recent_after=recent),
            {} if tree_missing(mods) else _snapshot_files(mods, skip_leaf=("index", "config"), recent_after=recent),
            gitcall.git(wt, "rev-parse", "--verify", "HEAD", env=wt_env))


def _clean_after_cleanup(state, wt, locked, before=None, *, after_cleanup=True):
    """Prove `wt` still matches its settled commit with no remaining local work."""
    from . import land
    if not os.path.samestat(locked, wt.lstat()):
        raise ValueError("it was replaced during cleanup" if after_cleanup else "it was replaced during removal")
    repo, branch, repo_env, wt_env = _cleanup_env(state, wt)
    ref = f"refs/heads/{branch}"
    if (gitcall.in_progress(wt, *gitcall.STOPS)
            or gitcall.git(wt, "symbolic-ref", "--quiet", "HEAD", env=wt_env) != ref
            or not gitcall.common_dir(wt, wt_env).samefile(gitcall.common_dir(repo, repo_env))):
        raise ValueError(f"cannot confirm {ref} in {repo}" + (" after cleanup" if after_cleanup else ""))
    own = gitcall.git_dir(wt, wt_env)
    if not after_cleanup and (not tree_missing(own / "index.lock") or not tree_missing(own / "HEAD.lock")):
        raise ValueError("a git lock is present in the checkout")
    original_head = None if after_cleanup else _read_regular(own / "HEAD")
    head = gitcall.git(wt, "rev-parse", "--verify", "HEAD", env=wt_env)
    if (gitcall.git(repo, "rev-parse", "--verify", ref, env=repo_env) != head
            or (before is not None and head != before[2])
            or head != _expected_commit(state, repo, repo_env)):
        raise ValueError("cleanup left commits on the branch" if after_cleanup
                         else "the branch moved past its settled commit")
    artifacts = state.get("artifacts", ())
    with ExitStack() as held:
        original, idx_env = (None, wt_env) if after_cleanup else _index_copy(own, wt_env, held)
        gitcall.refuse_undone_deletions(wt, artifacts, idx_env, rev=head)
        gitcall.refuse_mixed_staged(wt, artifacts, idx_env, rev=head)
        if after_cleanup:
            # Deletions of committed files carry no new work (`_restore_cleaned` treats them the same way).
            if (gitcall._diff_paths(wt, "--cached", "--diff-filter=d", head, env=idx_env, check=True)
                    or gitcall._diff_paths(wt, "--diff-filter=d", env=idx_env, check=True)
                    or gitcall.hidden_edits(wt, idx_env, lambda path: os.path.lexists(Path(wt, path)))):
                raise ValueError("cleanup left changes in the checkout")
        else:
            excused = land._absent_sparse(wt, idx_env)
            if (gitcall._diff_paths(wt, "--cached", head, env=idx_env, check=True)
                    or gitcall._diff_paths(wt, env=idx_env, check=True)
                    or gitcall._listing(wt, "-c", "core.safecrlf=false", "-c", "core.warnAmbiguousRefs=false",
                                        "diff-index", "--cached", "--ignore-submodules=none",
                                        "--no-renames", "--name-only", "-z", head, "--", check=True, env=idx_env)
                    or gitcall.hidden_edits(wt, idx_env, lambda path: path not in excused)):
                raise ValueError("the checkout has uncommitted changes")
        tracked = set(filter(None, gitcall._listing(wt, "ls-files", "-z", check=True, env=idx_env).split("\0")))
    after_wt, mods = _snapshot_files(wt, skip_top=(".git",)), own / "modules"
    if not after_cleanup and (_read_regular(own / "index") != original or _read_regular(own / "HEAD") != original_head
                              or not os.path.samestat(locked, wt.lstat())):
        raise ValueError("the checkout changed during verification")
    if before is not None:
        if changed := _diff_snapshots(wt, before[0], after_wt, allow_junk=True, skip=tracked):
            raise ValueError(f"cleanup left {gitcall.shown(changed)} in the checkout")
        after_mods = {} if tree_missing(mods) else _snapshot_files(mods, skip_leaf=("index", "config"))
        if _diff_snapshots(mods, before[1], after_mods):
            raise ValueError("cleanup left submodule changes in the checkout")
        return head
    # Without a pre-cleanup snapshot, keep any non-tracked entry or submodule data on uncertainty.
    if not tree_missing(mods):
        raise ValueError("cannot confirm submodule state" + (" after earlier cleanup" if after_cleanup else ""))
    junk_ok = (lambda mode: not stat.S_ISLNK(mode)) if after_cleanup else stat.S_ISREG
    for path, (fp, _) in after_wt.items():
        if path not in tracked and not (junk_ok(fp[2]) and _junk_path(path)):
            raise ValueError(f"cleanup left {gitcall.shown(path)} in the checkout" if after_cleanup
                             else f"{gitcall.shown(path)} is not in its settled commit")
    return head


def _take_checkout(state, wt, log, keep_branch, *,
                   locked, only_if=None, receipt=None, automatic=False, on_deleted=None,
                   keep_cleanup_work=False, cleanup_before=None, after_cleanup=True):
    """`_remove_checkout`'s last step, once nothing holds the checkout back."""
    from . import gc, run
    repo, branch = state.get("repo"), state.get("branch")
    run_dir = receipt.run_dir if receipt is not None else None
    own_locks = (wt,) if locked else ()
    removed_tree = not locked
    source = receipt if receipt is not None else state

    def check_activity():
        if only_if is not None and not only_if(state, own_locks):
            raise ValueError("it is in use or no longer eligible")

    def check_removal():
        nonlocal tip
        # Project cleanup can leave a closed draft. Keep the process scan last.
        if automatic and not keep_branch and not gc._expired_checkout_eligible(run_dir, state, tip=tip):
            raise ValueError("it no longer matches its delivery")
        if keep_cleanup_work and not removed_tree and not keep_branch:
            head = _clean_after_cleanup(source, wt, locked, cleanup_before, after_cleanup=after_cleanup)
            if tip and head != tip:
                raise _BranchMoved("the run branch moved during removal")
            tip = head
        check_activity()

    # Even the first process scan can outlast the repository at this path.
    layout = gitcall.checkout_layout(repo) if locked else None
    if locked and not layout:
        return _refuse(state, wt, log, "could not confirm its repository", run_dir)
    env = gitcall.project_env(repo) if locked else None

    tip = None
    if automatic and locked and not keep_branch:
        # Legacy receipts have no delivery SHA. Bind the branch to the clean
        # checkout's proof now, before removing the only way to retry it.
        tip = run.git(repo, "rev-parse", "--verify", f"refs/heads/{branch}", env=env)
        if not tip:
            raise ValueError("could not confirm the run branch")
    elif keep_cleanup_work and not locked and not keep_branch:
        repo_env = {**gitcall.project_env(repo), "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"}
        tip_now = run.git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False, env=repo_env)
        if tip_now and tip_now != _expected_commit(source, repo, repo_env):
            raise ValueError("cleanup left commits on the branch")

    def verify_repo(*, commit=None):
        # A readable layout alone cannot tell whether Git can still open it.
        common = gitcall.common_dir(repo, env)
        if common != layout[2] or gitcall.checkout_layout(repo) != layout:
            raise ValueError("could not confirm the same repository")
        if tip and commit and commit != tip:
            raise _BranchMoved("the run branch moved during removal")
        return common

    check_removal()
    if not locked:
        # Git can remove a directory that returned since our failed open.
        verify = gc.retire_missing_checkout(repo, wt, branch)
    else:
        verify = verify_repo
        if gitcall.checkout_layout(repo) != layout:
            return _refuse(state, wt, log, "its repository changed during cleanup", run_dir)
        if not os.path.samestat(locked, wt.lstat()):
            return _refuse(state, wt, log, "it was replaced during cleanup", run_dir)
        dot = wt / ".git"
        before = dot.lstat()
        try:
            # Removing the last registration can also remove .git/worktrees.
            with gitcall.changing_common_dir(layout) as updated:
                code, out = run.git_out(repo, "worktree", "remove", "--force", str(wt), env=env)
                if code == 0:
                    layout = updated()
        except run.Stopped as exc:
            log(f"WARN could not remove worktree {wt}: {exc}")
            return False
        if code != 0:
            # Git can take the gitfile before failing on build output. A second
            # removal could then take files written after Git finished.
            partial = tree_missing(dot)
            if partial:
                check_activity()
            else:
                if only_if is None:
                    only_if = gc._checkout_idle
                observed = _unregistered(dot, locked, verify_repo, check_removal, receipt, env)
                if not observed:
                    return _refuse(state, wt, log, out, run_dir)
                tip = retention.delivered_commit(receipt)
            if (wt.parent != config.WT or not retention.safe(wt)
                    or not os.path.samestat(locked, wt.lstat())):
                return _refuse(state, wt, log, "could not confirm the same checkout", run_dir)
            if partial:
                if not stat.S_ISREG(before.st_mode) or not tree_missing(dot):
                    return _refuse(state, wt, log, out, run_dir)
                log(f"WARN could not remove worktree {wt}: {out}")
                return False
            if retention._stat_fingerprint(before) != retention.fingerprint(dot):
                return _refuse(state, wt, log, "its gitfile changed during cleanup", run_dir)
            if not gc._remove_observed(wt, observed) or not tree_missing(wt):
                return _refuse(state, wt, log, "it changed during removal", run_dir)
        removed_tree = True

    def kept():
        # Record only exceptions to the ending. A missing checkout cannot vouch for a
        # possibly reused branch name.
        if (locked and receipt is not None and not receipt.get("branch_removed")
                and run_record.branch_gone(receipt)):
            receipt["branch_kept"] = state["branch_kept"] = branch
        return True

    if keep_branch or (not locked and automatic):
        return kept()
    check_removal()
    try:
        dropped = drop_local_branch(repo, branch, log, verify=verify)
    except _BranchMoved as exc:
        if not (automatic or keep_cleanup_work):
            raise
        log(f"WARN kept branch {branch}: {exc}")
        return kept()
    if dropped is False and not locked:
        return _refuse(state, wt, log, "could not release its branch", run_dir)
    if dropped is True:
        # A later deletion also overrides retention implied by the original ending.
        if (receipt is not None and (not locked or receipt.get("branch_kept") == branch)
                and not run_record.branch_gone(receipt)):
            receipt["branch_removed"] = True
        state["branch_removed"] = branch
        if on_deleted is not None:
            on_deleted(branch)
    return dropped is not False
