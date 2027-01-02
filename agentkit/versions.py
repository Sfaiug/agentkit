"""ak's own versions: ~/agentkit swapped whole for the next one, in one step.

The tick moved ~/agentkit in place, and git moves a checkout's files before its HEAD: a git
killed in a run's worktree left a lock that failed a move half way, every tick after found the
checkout `dirty`, and nothing went live for nineteen hours.  Now each version is checked out
whole beside it, under `VERSIONS`, as a worktree of ak's repository at `REPOSITORY`, and one
rename(2) exchanges the two directories: a move cut off anywhere before that leaves ~/agentkit
as it was, and nothing after it matters to what runs.  Every path stays what it was -- the cron
line, hooks, links and the project all name ~/agentkit -- and the version swapped out waits
under `VERSIONS` until no process uses it, or on a Mac, which cannot tell, until a later version
is checked out in it (`_reuse`).  ~/agentkit is ak's own, never edited: what git
finds changed or added in a version swapped out keeps it there all the same.  Each version's
record in the repository is locked: a `git worktree prune` that could not see ~/agentkit would
take it, and without it no git works there and nothing moves it again.

A move is final only once a tick of the version it put live completes with its install.sh passed,
or on a standby a pass of it ends well (`final`), on any other client, which runs neither, once
that version starts after it (`update.update_agentkit`): until then the last final version is kept
(`kept`) for the way back (`back`), however many moves follow.

A clone at ~/agentkit is adopted at its first move, run or standby fetch.  Its repository
goes to `REPOSITORY`, a link left in its place, and each
worktree added from it is pointed there, so none breaks when the clone is swapped out.  Each
step is one rename or one write, and one cut off is done again by the next move.
"""

import ctypes
from contextlib import contextmanager, suppress
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

from . import config

REPOSITORY = "agentkit.git"     # in config.OWN: ak's repository, each version a worktree of it
VERSIONS = "versions"           # in config.OWN: a version checked out to go live, or swapped out
CAP = 30 * 60                   # one git step or install.sh, as update.STEP_CAP
AT_FDCWD = -100                 # Linux's, for renameat2
RENAME_EXCHANGE = 2             # renameat2's flag on Linux
RENAME_SWAP = 2                 # renamex_np's flag on macOS
LOCKED = "a version of ak's"   # why each version's record is locked, kept from any prune
NOT_RUN = (":!tests", ":!docs", ":!*.md")   # what no running process holds
CODE_ENV = "AK_RUN_CODE"        # the checkout a run's processes run: `enter`'s
GRANTED_ENV = "AK_SLOT_GRANTED"  # one exec's: the slot a resume holds, for the version it enters (`granted`)
KEEP = "keep/ak"                # under config.TMP: a link to the last final version's bin/ak


def repository():
    return config.HOME / REPOSITORY


@contextmanager
def holding():
    directory = config.HOME / VERSIONS
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield directory
    finally:
        os.close(fd)


def _prepare_watch(path):
    """Compile the largest import before exec so the controller doesn't keep the compiler's memory."""
    if (path == config.REPO or sys.modules.get("agentkit.watch") is None
            or sys.dont_write_bytecode or sys.pycache_prefix is not None):
        return
    try:
        from importlib.util import cache_from_source
        import py_compile
        package = path / "agentkit"
        source = package / "watch.py"
        if package.is_symlink() or os.path.lexists(package / "__pycache__"):
            return
        info = source.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            # enter inherits PYTHONOPTIMIZE but drops the launcher's -O and -OO.
            level = os.environ.get("PYTHONOPTIMIZE") or "0"
            optimize = int(level) if re.fullmatch(r"\s*[+-]?\d+", level, re.ASCII) else 1
            if not 0 <= optimize < 2**31:
                optimize = 1
            # Higher levels have distinct cache names but compile() stops at 2.
            cache = cache_from_source(str(source), optimization=optimize or "")
            py_compile.compile(str(source), cfile=cache, optimize=min(optimize, 2), doraise=True)
    except Exception:
        pass    # leave it to the normal import


@contextmanager
def checkout(code=None):
    """A stable code path; only the swappable install needs a shared commit checkout."""
    source = Path.home() / "agentkit"
    path = Path(code) if code else config.REPO
    if path != source.resolve() and path.parent != config.HOME / VERSIONS:
        # as the process it enters names itself (`config.REPO`), so no link to it enters it again
        yield path.resolve()
        return
    with holding() as directory:
        if not (source / "bin" / "ak").is_file():
            source = config.REPO
        elif why := adopt(source):
            raise config.Error(why)
        commit = path.name if code and path.parent == directory else "HEAD"
        code, sha = git(source, "rev-parse", "--verify", f"{commit}^{{commit}}")
        if code:
            raise config.Error(f"cannot read ak version: {sha}")
        path = directory / sha
        if not path.exists():
            new = Path(tempfile.mkdtemp(prefix=f"{sha[:12]}.", dir=directory))
            code, said = git(source, "clone", "--quiet", "--shared", "--no-checkout", str(source), str(new))
            if not code:
                code, said = git(new, "checkout", "--quiet", "--detach", sha)
            if code:
                raise config.Error(f"cannot check out ak {sha[:12]}: {said}")
            new.rename(path)
            _prepare_watch(path)
        yield path.resolve()


def keep_link():
    """Where moves keep the last final version."""
    return config.TMP / KEEP


def keeper():
    """Whether a keeper puts back here a move nothing made final, the cron line running it
    (`back --when-broken`): on a home before each tick, and on a standby before each pass, either
    of which makes the move final.  No other client runs one, nor either: there the move makes
    itself final once the program it put live starts (`update.update_agentkit`)."""
    from . import standby     # here, not at the top: it imports this module
    return not config.server_alias() or (config.TMP / standby.FOLDER).is_dir()


def kept():
    """The last final version while a move is not final: the folder of the bin/ak
    `keep_link` names, else None."""
    try:
        return Path(os.readlink(keep_link())).parents[1]
    except OSError:
        return None


def relink(live):
    """The version the move to `live`'s commit replaced, linked at `keep_link` where a client's
    move linked none, as before clients kept one: else its install.sh failing left the retry, or
    a move on from it, nothing to put back to, and that move's `tidy` removed it.  `switch` names
    the folder it checks a commit out in for that commit, and the exchange leaves the version
    replaced there.  None where no such folder is left."""
    code, head = git(live, "rev-parse", "HEAD")
    for path in [] if code else sorted((config.HOME / VERSIONS).glob(f"{head[:12]}.*")):
        found = git(path, "rev-parse", "HEAD")
        if found[0] == 0 and found[1] != head:     # one cut off before its exchange holds `head`
            keep_link().parent.mkdir(parents=True, exist_ok=True)
            keep_link().symlink_to(path / "bin" / "ak")
            return path
    return None


def final(ended, completed=True):
    """A tick's end at `ended`, or a standby's pass's.  Only a tick that began from the folder at
    ~/agentkit now proves that version runs, and one that `completed` makes the move that put it
    live final, once no install.sh is owed (`update.PENDING`): a version that never installs is
    put back. Only a standby counts the hour from the end of the pass that moved it.
    On a home the first move starts the hour, even if a tick is still running."""
    from . import update     # here, not at the top: it imports this module
    link = keep_link()
    if not (config.BEGAN and os.path.lexists(link)):
        return
    with holding():     # as `switch` holds it from a move's link to its exchange
        replaced = kept()
        try:
            if config.server_alias() and replaced and os.path.samestat(config.BEGAN, os.stat(replaced)):
                os.utime(link, (ended, ended), follow_symlinks=False)
            elif (completed and os.path.samestat(config.BEGAN, os.stat(update.agentkit_dir()))
                    and not (config.STATE / update.PENDING).exists()):
                link.unlink(missing_ok=True)
        except OSError:
            pass        # no ~/agentkit: nothing of it ran


def enter(path, granted=None):
    """All imports and child commands come from the same checkout after this exec.  `granted`, the slot
    a resume holds (`run.grant`), goes with that exec alone, for the version entered to confirm (`granted`)."""
    os.environ[CODE_ENV] = str(path)
    os.environ["PATH"] = os.pathsep.join((str(path / "bin"), os.environ.get("PATH", os.defpath)))
    if path != config.REPO:
        from . import gitcall
        sys.stdout.flush()
        sys.stderr.flush()
        # A pinned checkout older than our git helper still resolves its pin on startup,
        # so drop inherited repository-local Git variables before replacing this process.
        for key in (*gitcall.LOCAL_ENV, "GIT_QUARANTINE_PATH"):
            if key not in gitcall.CALLER_CONTROLS:
                os.environ.pop(key, None)
        if granted is not None:
            os.environ[GRANTED_ENV] = json.dumps([os.getpid(), str(path), granted])
        os.execv(sys.executable, [sys.executable, str(path / "bin" / "ak"), *sys.argv[1:]])


def granted(pop=False):
    """What `enter` took along for this very process into this checkout, else None.  An older version passes
    it on to what it starts, and so does this process: only this pid here takes it, and not back from a waiter."""
    from . import waiter
    raw = os.environ.pop(GRANTED_ENV, None) if pop else os.environ.get(GRANTED_ENV)
    try:
        pid, path, held = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    mine = [pid, path] == [os.getpid(), str(config.REPO)] and isinstance(held, dict)
    return held if mine and not os.environ.get(waiter.SLOT_WAIT_ENV, "").strip() else None


def live():
    """The checkout a seat runs, and what its server runs for it: ~/agentkit, whichever process
    starts it -- a run on a version under `VERSIONS`, a worktree, another clone -- as a seat
    outlives them all; this one where there is no ~/agentkit."""
    from . import update     # here, not at the top: it imports this module
    return update.agentkit_dir() if update.agentkit_dir().is_dir() else config.REPO


def installed_ak():
    """The bin/ak that starts work serving runs of every version, the lander and a project's live
    follower: the installed one, ~/.local/bin/ak, else this version's.  Owner, 5 Nov 2026: a fix
    to it takes effect when installed, not once no run launched before starts it."""
    path = Path.home() / ".local" / "bin" / "ak"
    return path if path.is_file() else config.REPO / "bin" / "ak"


def unpinned(env):
    """`env` without what `enter` put in it, for what outlives this process: no version's `bin`
    on its PATH, whose `ak` would run that version, and no `CODE_ENV`."""
    kept = {key: value for key, value in env.items() if key != CODE_ENV}
    if "PATH" in kept:
        kept["PATH"] = os.pathsep.join(entry for entry in kept["PATH"].split(os.pathsep)
                                       if Path(entry).parent.parent != config.HOME / VERSIONS)
    return kept


def _fresh_conflict(state):
    """Whether `state` is an approved task's, parked in its line or queued from there, whose only
    verdict is a conflict nothing has begun to fix.  The record is matched whole: a key more says
    something else happened too, and that run keeps its version."""
    from . import record  # here, not at the top: every command starts in this module
    wait, review = state.get("waiting_on"), state.get("review")
    if not (isinstance(wait, dict) and isinstance(review, dict)):
        return False
    fix, joined = wait.get("fix"), wait.get("joined")
    return ((state.get("state") == "waiting"
             or state.get("state") == "queued" and state.get("resume_from") == "waiting")
            and wait.keys() == {"line", "joined", "fix"}
            and bool(record.text(wait, "line"))
            and record.finite_number(joined) and joined >= 0
            and isinstance(fix, dict) and fix.keys() == {"line", "log", "conflict"}
            and bool(record.text(fix, "line")) and bool(record.text(fix, "log"))
            and fix["conflict"] is True
            and review.get("verdict") == "PASS" and review.get("done_when") is True
            and state.get("verdict", "PASS") == "PASS"
            and not any(state.get(key) for key in ("landing_reds", "review_pending", "review_pr")))


def pinned(state):
    """The `ak_checkout` `state` keeps, if any: a run that ended in `error` has no process left
    that depends on its version, so resuming it runs the installed ak, as does one ended for
    rescoping, so that the installed ak's refusal holds for it whichever version ended it, and
    one delivering the line's green verdict until its slot admits it on the installed ak
    (`run.run_slot`), as its landing is the installed ak's (`land.start_line`): a verdict an
    older lander saved it is the installed ak's to refuse.  An approved change the lander just
    found in conflict (`_fresh_conflict`) has its whole fix ahead, so that too is the installed
    ak's: an older one sent it back for a check of its own once settled."""
    from . import land, transitions  # here, not at the top: every command starts in this module
    if not state or state.get("state") == "error" or transitions.rescoped(state) or (
            state.get("state") != "running"
            and isinstance(wait := state.get("waiting_on"), dict) and land.green_delivery(wait)) or (
            state.get("state") == "queued" and state.get("resume_from") == "error") or (
            _fresh_conflict(state)):
        return None
    return state.get("ak_checkout")


def dispatch(argv):
    from . import worker
    if argv[:2] == ["run", "--lander"]:
        with checkout(config.REPO) as path:
            enter(path)
    elif (argv[:1] == ["hand-in"] and os.environ.get(worker.RUN_MARKER)
            and (path := os.environ.get(CODE_ENV))):
        enter(Path(path))
    # a resume entering the version its slot was won for stays whatever a replacement pinned since:
    # there it tells its own slot from one taken since (`granted`)
    elif argv[:2] in (["run", "resume"], ["run", "merge"]) and not granted():
        from . import record, waiter
        args = [arg for arg in argv[2:] if arg != "--bg"] if argv[1] == "resume" else argv[2:]
        run_dir = (config.RUNS / args[0]
                   if args and Path(args[0]).name == args[0] and args[0] not in (".", "..") else None)
        state = (record.read_state(run_dir) if run_dir else None) or {}
        # one in flight, resumed from outside its run, may end before the version it names reads it
        # again, as one that version carries on and this one refuses (`transitions.rescoped`): this
        # one decides, and its slot enters that version for the work (`run.run_slot`); so does a
        # returning continuation (waiter or head pickup), which tells its own receipt from a replacement's pin
        in_flight = argv[1] == "resume" and (bool(os.environ.get(waiter.SLOT_WAIT_ENV, "").strip()) or (
            state.get("state") in record.ACTIVE and os.environ.get(config.RUN_DIR_ENV) != str(run_dir)))
        if code := not in_flight and pinned(state):
            with checkout(code) as path:
                enter(path)
        elif (argv[1] == "resume" and state
              and config.REPO != live() and config.REPO.parent == config.HOME / VERSIONS):
            sys.stdout.flush()
            sys.stderr.flush()
            os.execve(sys.executable, [sys.executable, str(live() / "bin" / "ak"), *argv],
                      unpinned(os.environ))
    if config.REPO.parent == config.HOME / VERSIONS:
        enter(config.REPO)


def git(where, *args):
    """(exit code, what git said) of one git command at `where`, looking for no repository
    above it and ignoring inherited repository-local git variables; 1 when it could not run."""
    from . import gitcall
    return run(["git", "-C", str(where), *args],
               **{**dict.fromkeys((*gitcall.LOCAL_ENV, "GIT_QUARANTINE_PATH")),
                  "GIT_CEILING_DIRECTORIES": os.path.dirname(os.path.abspath(where))})


def run(cmd, cwd=None, **env):
    """(exit code, what `cmd` said); 1 when it could not run or ran past `CAP`.  All it started
    stops with it, past the cap or with this process cut off: a checkout left running would go on
    writing in the version removed for it, its own session keeping it from any ^C.  A `None`
    value in `env` drops that variable from the child environment."""
    child = {k: v for k, v in {**config.child_env(), **env}.items() if v is not None}
    try:
        with subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, start_new_session=True, encoding="utf-8",
                              errors="replace", env=child) as proc:
            try:
                out, err = proc.communicate(timeout=CAP)
            except subprocess.TimeoutExpired as exc:
                return 1, str(exc)
            finally:
                if proc.returncode is None:     # not waited for, so its group is still its own
                    os.killpg(proc.pid, signal.SIGKILL)
    except OSError as exc:
        return 1, str(exc)
    return proc.returncode, (out + err).strip()


def owned(live):
    """git's record of `live`, the one its .git names, when it is a version checked out here;
    None for somebody's clone."""
    try:
        named = (live / ".git").read_text().removeprefix("gitdir: ").strip()
    except OSError:         # a repository of its own, a link to one, or none
        return None
    record = Path(live, named).resolve()
    return record if record.parent.parent == repository().resolve() else None


def finish(live):
    """The link an adoption cut off between its two renames left out, put in: until then git
    finds no repository at `live`, and nothing could move it.  The version live locked: the code
    before the lock put it live without one."""
    if repository().is_dir() and not os.path.lexists(live / ".git"):
        (live / ".git").symlink_to(repository())
    record = owned(live)
    if record and record.is_dir():      # a record gone, no lock brings back
        # as `git worktree lock` writes it, which finds a record by the path held in it: a swap
        # cut off before its repair leaves that path the version swapped out's
        (record / "locked").write_text(f"{LOCKED}\n")


def adopt(live):
    """Make the clone at `live` one a version can be swapped in for: "" once it is, or why not."""
    repo, dot = repository(), live / ".git"
    if owned(live):
        return ""
    if not os.path.lexists(repo):
        if dot.is_symlink() or not dot.is_dir():
            return f"{dot} is no repository of its own"
        try:
            dot.rename(repo)
        except OSError as exc:
            return f"{dot} could not move to {repo}: {exc}"
    finish(live)
    if dot.resolve() != repo.resolve():
        return f"{dot} is not {repo}, which is there already"
    # a worktree added from the clone names its repository by the clone's path, which goes
    # with the clone: each is pointed at where the repository is now, as git itself would
    for admin in (repo / "worktrees").glob("*"):
        admin = admin.resolve()
        try:
            gitfile = Path(admin, (admin / "gitdir").read_text().strip())
            named = Path(gitfile.parent, gitfile.read_text().removeprefix("gitdir: ").strip())
            if named != admin and named.resolve() == admin:
                gitfile.write_text(f"gitdir: {admin}\n")
        except OSError:
            continue        # gone, or none of this repository's: `git worktree prune`'s
    return ""


def preserve(tip):
    return not git(repository(), "update-ref", "--no-deref", f"refs/replaced/{tip}", tip)[0]


def restore_checkout(saved, branches):
    """Build the index out of git's sight, two levels below the repository so the record's
    commondir (../..) works.  A missing commit leaves nothing for git to trip over."""
    own = repository()
    target = own / "worktrees" / saved.name
    head = (saved / "HEAD").read_text().strip()
    if head.startswith("ref: ") and head[5:] not in branches:
        return
    with tempfile.TemporaryDirectory(dir=own) as fresh:
        new = shutil.copytree(saved, Path(fresh, saved.name))
        if git(new, "--git-dir=.", "read-tree", "HEAD^{commit}")[0]:
            return
        if (target / "HEAD").exists():
            old = (target / "HEAD").read_text().strip()
            if old != head and not old.startswith("ref: ") and not preserve(old):
                return
        target.mkdir(parents=True, exist_ok=True)
        exchange(new, target)


def exchange(one, other):
    """Swap the directories at `one` and `other` in one rename(2)."""
    libc = ctypes.CDLL(None, use_errno=True)
    paths = os.fsencode(one), os.fsencode(other)
    if hasattr(libc, "renameat2"):
        failed = libc.renameat2(AT_FDCWD, paths[0], AT_FDCWD, paths[1], RENAME_EXCHANGE)
    elif hasattr(libc, "renamex_np"):
        failed = libc.renamex_np(*paths, RENAME_SWAP)
    else:
        raise OSError(errno.ENOSYS, "no rename here swaps two directories", str(one))
    if failed:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(one), None, str(other))


def remove(path):
    """A version under `VERSIONS` and git's record of it, gone."""
    from . import retention
    if git(repository(), "worktree", "remove", "--force", "--force", str(path))[0]:
        if retention.safe(path):        # never through a link
            shutil.rmtree(path, ignore_errors=True)
        git(repository(), "worktree", "unlock", str(path))
        git(repository(), "worktree", "prune")


def repair(*paths):
    """Did each version's record of where it is come out right?  A swap leaves the two crossed."""
    # the clone adopted is no worktree of the repository, and git would fail the lot over it
    return git(repository(), "worktree", "repair", *(str(path) for path in paths
                                                     if (path / ".git").is_file()))[0] == 0


def _busy(path, held):
    """Whether `path` resolves to a held location, failing closed if resolution fails."""
    from . import retention     # here, not at the top: every command starts in this module
    try:
        return retention.busy(path.resolve(), held)
    except (OSError, RuntimeError):
        return True


def tidy(live):
    """Each version under `VERSIONS` no process uses or move keeps (`kept`), and that holds
    nothing git finds changed or added in it, gone.  Each worktree's record of where it is is put
    right first: one swap cut off before it left the two crossed, and git would remove the wrong
    one's."""
    with holding():
        _tidy(live)


def _repair_all(live):
    # A swap cut short can leave another record naming live. Git can rewrite live/.git
    # from that stale record if we give it only the two paths just swapped.
    try:
        found = sorted((config.HOME / VERSIONS).iterdir())
    except OSError:
        return
    return found if repair(live, *found) else None


def _tidy(live):
    from . import gc
    found = _repair_all(live)
    if found is None:
        return      # a record still crossed would have git remove the live one's
    held, keep = gc.tmp_processes()[0], kept()
    if held is None:
        return      # unknown process use keeps every version; skip every git status
    for path in found:
        if path == keep or _busy(path, held):
            continue    # skip git status for a version this pass cannot remove
        # A NUL survives run() stripping whitespace even when the whole filename is spaces.
        code, untracked = git(path, "--no-optional-locks", "ls-files", "-z", "--others",
                              "--exclude-standard", "--directory", "--no-empty-directory")
        if not code and untracked:
            continue
        # A file can arrive after the listing, even where status.showUntrackedFiles is no.
        code, changes = git(path, "--no-optional-locks", "status", "--porcelain", "--untracked-files=normal")
        # a checkout cut off part way lists only what it never wrote: nobody's work; a status
        # git could not read proves nothing
        changed = code != 0 or any(line[:2] not in (" D", "D ") for line in changes.splitlines())
        # re-resolve after status: a link can change to a held path while git runs
        if not changed and path != keep and not _busy(path, held):
            remove(path)


def keep_times(live, new, commit):
    """A landing that brings nothing a process runs keeps the modules' times, so no process open
    on them finds its code moved (`update.code_moved`) and restarts for nothing."""
    if git(live, "diff", "--quiet", "HEAD", commit, "--", ".", *NOT_RUN)[0]:
        return
    try:
        for path in (new / "agentkit").glob("*.py"):
            old = (live / "agentkit" / path.name).stat()
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    except OSError:
        pass            # a time not kept costs one restart


def _reuse(live, new, commit, keep):
    """Whether `new`, an empty folder, now holds `commit`, checked out in a version swapped out before.
    On a Mac alone: nothing there says what a process uses, so `tidy` removes no version and each
    move would leave one more.  Git writes over nobody's change, and a version with a change or a
    commit of its own in it stays as it is, as does the way back, `keep`.  A process still working
    in the one taken finds `commit`'s files there: none of ak's is, each goes by ~/agentkit."""
    taken = None, owned(live), keep and owned(keep)     # None: no version made here, as the clone adopted

    def free(at):
        with suppress(OSError, ValueError, RuntimeError):     # one that cannot be read is not
            return (owned(at) not in taken
                    and not git(at, "merge-base", "--is-ancestor", "HEAD", commit)[0]
                    and git(at, "--no-optional-locks", "status", "--porcelain",
                            "--untracked-files=normal") == (0, ""))

    for path in sorted(new.parent.iterdir()) if sys.platform == "darwin" else ():
        if (keep and path.name == keep.name) or not free(path):
            continue
        try:
            path.rename(new)    # from here on under a name nothing else has; a link never gets it
        except OSError:
            continue
        if free(new) and not git(new, "checkout", "--quiet", "--detach", commit)[0] and free(new):
            for module in (new / "agentkit").glob("*.py"):
                module.touch()      # as in a new checkout, for `update.code_moved`
            return True
        new.rename(path)
        new.mkdir()
    return False


def switch(live, commit, *, rollback=False, cleanup=None):
    """Put `commit` live at `live`, swapped in whole: "" once it is or there is nothing to move,
    None to wait for a tick, else why it failed. Forward only, except a rollback to an ancestor."""
    from . import update
    live = live.resolve()       # a link at ~/agentkit stays, and what it names is swapped
    if rollback:
        if git(live, "merge-base", "--is-ancestor", commit, "HEAD")[0]:
            return f"{commit[:12]} is not an ancestor of what {live} has"
    elif git(live, "merge-base", "--is-ancestor", commit, "HEAD")[0] == 0:
        return ""
    elif git(live, "merge-base", "--is-ancestor", "HEAD", commit)[0] != 0:
        return f"{commit[:12]} is not ahead of what {live} has"
    with holding():
        why = adopt(live)
    if why:
        return why
    # An intermediate version can only be tidied once the exchange has moved it out.
    intermediate = not rollback and kept()
    if not intermediate:
        tidy(live)
    new = Path(tempfile.mkdtemp(prefix=f"{commit[:12]}.", dir=config.HOME / VERSIONS))
    reused = _reuse(live, new, commit, kept())
    code, said = (0, "") if reused else git(repository(), "worktree", "add", "--quiet", "--detach",
                                            "--lock", "--reason", LOCKED, str(new), commit)
    if code:
        remove(new)
        return f"{commit[:12]} could not be checked out in {new}: {said}"
    keep, pending = keep_link(), config.STATE / update.PENDING
    owed = pending.exists()
    try:
        new.chmod(live.stat().st_mode & 0o7777)    # mkdtemp's is the owner's alone
        keep_times(live, new, commit)
        with holding():     # a tick of the version replaced, completing between them, would take it
            # A tick may have started during checkout and can still confirm this folder.
            deferred = not rollback and update._waits_for_tick()
            if not deferred:
                # From the exchange on, even a move cut short owes the new install.
                pending.touch()
                # before the exchange, which leaves the version replaced at `new`: a move cut off
                # right after it is kept too. Further moves keep both the link and its time.
                if not rollback and not os.path.lexists(keep):
                    keep.parent.mkdir(parents=True, exist_ok=True)
                    keep.symlink_to(new / "bin" / "ak")
                exchange(live, new)
    except OSError as exc:
        if not owed:
            pending.unlink(missing_ok=True)
        if kept() == new:       # nothing was replaced
            keep.unlink(missing_ok=True)
        if not reused:
            remove(new)
        return f"{new} could not be swapped in for {live}: {exc}"
    if deferred:
        if not reused:
            remove(new)     # outside holding() so the tick can finish
        return None
    if rollback:
        keep.unlink(missing_ok=True)
    if not intermediate:
        repair(live, new)
    elif cleanup is None:
        tidy(live)
    else:
        with holding():
            _repair_all(live)
        cleanup.callback(tidy, live)
    return ""
