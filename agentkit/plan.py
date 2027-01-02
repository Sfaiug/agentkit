"""A session's plan: one line per outcome, with the check that proves it.

`ak plan add "<outcome>" --check '<cmd>'` runs the check on a clean checkout of the project's
default branch and refuses one that already passes there: a check that passes before the work
proves nothing, and one that never finishes there could never tick; in a turn that reached the
live host, one that passes is written done, the work being done there.  `ak plan check <n> '<cmd>'`
puts another check in a line's place -- the seat's own test where a review follow-up came
checked by the reviewer's probe -- when it fails on the commit the line's check was proven
failing on, which the line names (a line from before lines named one takes it unproven).  `ak plan` ticks each check line whose check now passes on
its project's default branch, then lists the lines, numbered; with none open it makes the done
check they owe (`done_check.owed`), and with that finding no gap the seat's work is done
(`finished`).  The plan is the seat's `plan-<seat>.md`, the
file the menu's bar counts, and a line names its outcome, its check, the project, when it was written and, for a check, the commit it failed on then:

    - [ ] each session sees its project · check: `python3 tests/test_x.py` · agentkit · written 2026-10-02 12:40 on 0123456789ab
"""

import codecs
import fcntl
import json
import marshal
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from functools import cache
from pathlib import Path

from . import box, command_help, config, gitcall, guard, history, look, parsed, retention, task, terminal

CHECK_LIMIT = 600    # an unfinished check proves nothing
# an eye line, from before every line had a check, reads done: how a change looks is the
# owner's to judge once it is live, never a line the seat waits on
EYE = "your eye"
DEFERRED = " · deferred"
STAMP = "%Y-%m-%d %H:%M"
WHEN = r"\d{4}-\d\d-\d\d \d\d:\d\d"
LINK_WRITTEN = re.compile(rf"(?:^|\s+)· written {WHEN}\Z")
COMMIT = r"[0-9a-f]{7,40}"
LINE = re.compile(r"^- \[(?P<mark>[ x])\] (?P<what>.+?) · (?:check: `(?P<check>[^`]+)`|"
                  + EYE + r") · (?P<project>.+?)(?P<deferred>" + re.escape(DEFERRED) + r")? · written "
                  rf"(?P<when>{WHEN})"
                  rf"(?: on (?P<base>{COMMIT}))?(?: · done (?P<done>.+))?$")


class UnreadablePlan(config.Error):
    """A plan file exists but could not be read."""


def seat():
    name = config.current_session()
    if not name:
        raise config.Error("ak plan belongs to a session; run it inside one")
    return config.resolve_session(name)


def names(name):
    """The names a seat's plan is read under: the one it goes by now, then every name whose
    rename pointer leads there."""
    while True:
        current = _current(name)
        every = [current, *config.aliases_of(current)]
        if _current(name) == current:
            return every


def _current(name):
    """The name the seat goes by on the disk now, in a pass of its own: a loop repaired takes its retry."""
    with look.aside(), look.one_look():
        return config.followed_session(name)[0]


def _newest(name, stamp, none):
    """The newest `stamp(each)`, (key, each, what) or None, of the seat's names, else `none(current)`;
    again until `name` and its name lead there now: a pointer moving takes its files to another seat."""
    while True:
        current, *_ = every = names(name)
        latest = max(filter(None, map(stamp, every)), default=none(current))
        with look.aside():
            if _current(name) == current and config.destination(latest[1] or current) == current:
                return latest


def forget(name):
    """A seat taking a name inherits none of the previous seat's plan, pictures, asks or done check."""
    for each in names(name):
        for kind in ("plan", "pictures", "check", "checked", "asks", "answers"):
            config.seat_file(kind, each).unlink(missing_ok=True)


def path(name):
    """The session's plan file: of its name and the names it was renamed from, the one
    written last -- a seat renamed still writes under the name it was launched with.  Read
    for the name the seat goes by now, and looked for again if a rename lands meanwhile."""
    def stamp(each):
        try:
            plan = config.plan_path(each)
            return plan.stat().st_mtime, each, plan
        except (FileNotFoundError, config.Error):
            return None
        except OSError as exc:      # a plan nothing can look at proves nothing done
            raise UnreadablePlan(f"cannot read the plan {plan}: {exc}") from None
    return _newest(name, stamp, lambda current: (0, current, config.plan_path(current)))[2]


def prompted(name):
    """When the last prompt went into that seat -- the line, or the owner's -- and the name it is
    stamped under, or (0, None) with none.  hooks/seat-state.sh stamps each prompt's moment in
    the stop file of the name its harness was launched with, which a rename leaves behind, and a
    turn that has since finished keeps it: of every name the seat had, the newest stamp is its
    running launch's."""
    return prompt_latch(name)[:2]


def prompt_latch(name):
    """(turn, launched, record) from the newest stop latch of `name` across renames, or (0, None, {}).
    Never waits on a FIFO in its place: a key the owner pressed waits for this (`codex_skip`)."""
    def stamp(each):
        try:
            data = config._read_json(config.stop_path(each))
            turn = data.get("turn")
        except (AttributeError, config.Error):
            return None
        return (turn, each, data) if isinstance(turn, (int, float)) and not isinstance(turn, bool) else None
    try:
        return _newest(name, stamp, lambda current: (0, None, {}))
    except config.Error:
        return 0, None, {}


_HELD = threading.local()


@contextmanager
def held(name):
    """The plan's lock, held from a read to its write by every writer -- `add`, `tick` and
    `verify` -- so none writes back a plan another changed meanwhile.  It is the seat's own
    lock (`notify.session_lock`), which a rename takes too and which settles on the name the
    seat goes by now: under it no rename moves the plan, and that name is what it yields.
    A writer inside it that took it again would wait on itself forever: that is an error."""
    from . import notify
    taken = getattr(_HELD, "names", set())
    if config.resolve_session(name) in taken:
        raise config.Error(f"the plan of {name} is already held here; a plan write cannot nest")
    with notify.session_lock(name) as current, look.aside():
        _HELD.names = taken | {current}
        try:
            yield current
        finally:
            _HELD.names = taken


def _text(plan):
    return plan.read_text(encoding="utf-8")


def saved_lines(name):
    """The plan's lines, None when it has no plan, and an error when it has one nothing can
    read -- an unread plan proves nothing done.  Read again only once it changed (`parsed`)."""
    plan = path(name)
    try:
        return parsed.read(plan, _text).splitlines()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise UnreadablePlan(f"cannot read the plan {plan}: {exc}") from None


def lines(name):
    return saved_lines(name) or []


def open_lines(name):
    """The plan's open lines `ak plan` wrote, each naming the project it is on, read under the
    plan's lock so a rename never moves the plan out from under the read."""
    with held(name) as current:
        return [line.strip() for line in lines(current)
                if LINE.match(line.strip()) and is_open(line)]


def write(name, text_lines):
    path_ = path(name)
    path_.parent.mkdir(parents=True, exist_ok=True)
    fresh = path_.with_name(path_.name + ".new")
    fresh.write_text("".join(f"{line}\n" for line in text_lines), encoding="utf-8")
    fresh.replace(path_)
    _redress(name)


def _redress(name):
    """The seat's bar, which counts this plan, dressed at once rather than at the next look.
    Under the seat's lock -- held on inside `held` -- so no rename retires the seat between
    finding it and dressing its bar, which would write a seat file back under the old name.
    A bar that cannot be dressed never fails the plan written."""
    try:
        from . import notify, orch, watch
        with notify.session_lock(name) as current:
            seat = orch.find(current) or {}
            # the locked seat alone: `find` falls back to the name's slug, another seat's lock
            if (config.normalize_session(seat.get("name")) == current and orch.on_own_server(seat)
                    and not any(seat.get(k) for k in orch.CLOSED)):
                watch.announce_state(seat)
    except Exception:
        pass


def project_of(name):
    """The checkout the seat is filed under, read under the seat's lock with the name it goes
    by now -- a rename takes the same lock: a line it writes names that project."""
    with held(name) as current:
        record = config.session_records().get(current) or {}
    repo = record.get("repo")
    if not repo or not (Path(repo) / ".git").exists():
        raise config.Error(f"{name} is filed under no project; run `ak orch project <checkout>` "
                           "first")
    return Path(repo)


def git_env():
    """The environment git and a check run in: nothing inherited routes them to another
    repository or brings back seat variables."""
    dropped = {"BASH_ENV", "ENV", "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
               "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE"}
    env = {key: value for key, value in config.child_env().items()
           if key not in dropped and not key.startswith(("AGENTKIT_", "AK_"))}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def root(repo):
    """The repository a checkout holds, as no other one can: the root commit of its HEAD (the
    first of several), abbreviated; None where it has none to read."""
    try:
        out = subprocess.run(["git", "-C", str(repo), "rev-list", "--max-parents=0", "HEAD"],
                             capture_output=True, text=True, timeout=30, env=git_env(),
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    roots = sorted(out.stdout.split()) if out.returncode == 0 else []
    return roots[0][:12] if roots else None


def named(repo, found=None):
    """How a line names the checkout it was written under, for good: its path (`~` for home)
    and the repository there, by its root commit -- `found`, read in the checkout its check
    ran in, where it has one."""
    path = repo.resolve()
    try:
        shown = f"~/{path.relative_to(Path.home().resolve())}"
    except ValueError:
        shown = str(path)
    found = found or root(repo)
    return f"{shown}#{found}" if found else shown


def place(name, project):
    """Where a line's check runs: the checkout it names, wherever the seat is filed now, and
    only while that checkout's repository still holds the root commit the line recorded -- a
    path moved or reused, a name another checkout shares, proves nothing, and a branch
    checked out there changes nothing."""
    shown, _, written = project.rpartition("#") if "#" in project else (project, "", "")
    try:
        path = Path(shown).expanduser()
        exists = path.is_absolute() and (path / ".git").exists()
    except (OSError, RuntimeError, ValueError):
        return None
    return path if exists and written and holds(path, written) else None


def holds(repo, commit, history=None):
    """Does that checkout's repository hold that commit -- the root its line recorded --
    whichever branch is checked out there?  With `history`, that revision must descend from
    it: a remote changed to another repository brings that one's history into the same
    objects, the old root still among them, so what a check runs on is held to its own."""
    if not re.fullmatch(COMMIT, commit):
        return False
    env = git_env()
    if not history:
        # The checkout must hold the root locally, even inside another repository.
        env.update(GIT_DIR=".git", GIT_NO_LAZY_FETCH="1")

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, timeout=30, env=env,
                              stdin=subprocess.DEVNULL)
    try:
        # every object so named, never a tag or branch of that name; with two, which one the
        # line recorded is unknown, and a tag object is no root
        found = git("rev-parse", f"--disambiguate={commit}").stdout.split()
        return (len(found) == 1 and git("cat-file", "-t", *found).stdout.split() == ["commit"]
                and (not history
                     or git("merge-base", "--is-ancestor", *found, history).returncode == 0))
    except (OSError, subprocess.TimeoutExpired):
        return False


@contextmanager
def verifying(name, wait=True):
    """One verification of the seat's plan at a time, from its read to its write-back, so a
    later one starts from the plan the last one left and on main as it is by then -- an older
    listing's result never lands over a newer one's.  The lock is a seat file a rename moves;
    one moved meanwhile is taken again where it is now.  Yields whether this process holds it:
    without `wait`, False at once where another does."""
    while True:
        with look.aside():    # the seat lock below follows the name on disk, even in a pass
            path = config.seat_file("verify", config.resolve_session(name))
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            # checked under the seat's lock, which a rename holds from its new name to its
            # last move: the file held is the one the seat's name reaches, never one a rename
            # is about to replace
            with held(name) as current:
                try:
                    now = config.seat_file("verify", current).stat()
                    mine = os.fstat(fh.fileno())
                    same = (now.st_dev, now.st_ino) == (mine.st_dev, mine.st_ino)
                except OSError:
                    same = False
            if same:
                yield True
                return


def _self_contained_modules(repo, source):
    if repo.is_relative_to(source) or (source.is_relative_to(repo) and source != repo / "node_modules"):
        return False
    # Package managers link workspace members back to the seat's editable source.
    pending = [source]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_symlink():
                    if not Path(entry.path).resolve(strict=True).is_relative_to(source):
                        return False
                elif entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
    return True


def _link_node_modules(repo, tree):
    modules = repo / "node_modules"
    if not modules.is_dir() or (tree / "node_modules").exists():
        return

    def contents(path):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise OSError("not a regular file")
            return file.read()

    locks = ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock",
             "pnpm-lock.yaml", "bun.lock", "bun.lockb")
    names = [name for name in locks if any(os.path.lexists(root / name) for root in (repo, tree))]
    try:
        if any(contents(repo / name) != contents(tree / name) for name in names or ["package.json"]):
            return
        source = modules.resolve(strict=True)
        if not _self_contained_modules(repo.resolve(), source):
            return
    except (OSError, RuntimeError):  # unreadable entries or a symlink loop
        return
    # Node searches parent directories. A local install can shadow this link and be removed safely.
    (tree.parent / "node_modules").symlink_to(source, target_is_directory=True)


@contextmanager
def default_branch(repo):
    """(its commit as `<sha12> <subject>`, the environment a check runs in, `checkout`): the
    project's current default branch, fetched first.  `checkout()` is a clean checkout of
    that commit (or the line's recorded commit when given one) made
    for one check and removed after it, so nothing one check writes or moves -- files, HEAD, a
    submodule -- is there for the next.  It sits beside runs' checkouts in `config.WT`, as
    the landing line's do: ak's history counts a repository under `.agentkit/tmp` as a test
    suite's throwaway, so a test keeping its fixtures in its own checkout read differently
    there than in a run.  A check gets the project's env file
    (`config.repo_env`), as a run's checks do: what git does not hold, such as the project's
    interpreter, it names there (ATLAS's `ATLAS_PYTHON`). `checkout.blob_sizes()` reads the
    pinned commit's file sizes without creating a checkout."""
    env = {**git_env(), **config.repo_env(repo)}

    def git(*args, cwd=repo, data=None):
        try:
            result = subprocess.run(["git", "-C", str(cwd), "-c", "core.hooksPath=/dev/null", *args],
                                    env=env, input=data, stdin=subprocess.DEVNULL if data is None else None,
                                    capture_output=True, text=True, errors="replace", timeout=60)
        except subprocess.TimeoutExpired:
            raise config.Error(f"cannot check {repo.name}'s default branch: git did not finish") from None
        if result.returncode:
            raise config.Error(f"cannot check {repo.name}'s default branch: {result.stderr.strip()}")
        return result.stdout.strip()

    gitcall.no_auto_gc(repo)
    git("fetch", "-q", "origin")
    git("remote", "set-head", "origin", "--auto")
    base = git("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    sha = git("rev-parse", "--verify", f"{base}^{{commit}}")
    commit = git("log", "-1", "--format=%h %s", "--abbrev=12", sha)

    @contextmanager
    def checkout(at=sha):
        config.WT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=config.WT, prefix="plan-") as tmp:
            tree = Path(tmp) / "main"
            try:
                git("worktree", "add", "--detach", str(tree), at)
                _link_node_modules(repo, tree)
                yield tree
            finally:
                if tree.exists():
                    try:
                        git("worktree", "remove", "--force", str(tree))
                    except config.Error:
                        # one a check put a submodule in: git will not remove it, so it goes
                        shutil.rmtree(tree, ignore_errors=True)
                        git("worktree", "prune")

    def promisors():
        """The remotes git itself asks for a missing object, in its order."""
        names = []
        for entry in git("config", "--list", "-z").split("\0"):
            key = entry.partition("\n")[0]
            section, _, rest = key.partition(".")
            name, _, setting = rest.rpartition(".")  # a remote's name can hold dots
            if section == "remote" and name and (setting == "partialclonefilter" or (
                    setting == "promisor" and git("config", "--bool", key) == "true")):
                names.append(name)
        # Git reads extensions from the repository's own config and asks that remote last.
        last = git("config", "--local", "--default=", "extensions.partialClone")
        return [*dict.fromkeys(name for name in names if name != last), *([last] if last else [])]

    def missing():
        objects = git("rev-list", "--objects", "--no-object-names", "--missing=print", "--no-walk", sha)
        return "".join(oid[1:] + "\n" for oid in objects.splitlines() if oid.startswith("?"))

    def blob_sizes():
        # In a partial clone ls-tree would fetch each missing blob on a separate connection.
        wanted = missing()
        failure = None
        for remote in promisors() if wanted else ():
            try:
                # A missing tree needs its contents too, whatever the clone's usual filter.
                git("fetch", "--stdin", "--no-filter", "--no-tags", "--no-prune",
                    "--no-recurse-submodules", "--no-write-fetch-head", "--", remote, data=wanted)
            except config.Error as error:
                failure = error  # another remote may have what this one lacks
            wanted = missing()
            if not wanted:
                break
        if wanted and failure:
            raise failure
        # No filenames in the output. Gitlinks have no blob to check out.
        sizes = git("ls-tree", "-r", "--format=%(objectsize)", sha)
        return [int(size) for size in sizes.splitlines() if size != "-"]

    checkout.blob_sizes = blob_sizes

    def stop(signum, _frame):
        # Tool timeouts send SIGTERM; repeated requests must let cleanup finish.
        signal.signal(signum, signal.SIG_IGN)
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, stop)
    try:
        yield commit, env, checkout
    finally:
        signal.signal(signal.SIGTERM, previous)


# Only Bash's exit gives a verdict. Neither a launcher error nor a helper killed
# after starting Bash can supply one. Keep the environment out of both launchers
# (even Python startup can add LC_CTYPE).
_CHECK = r"""
import marshal
import os
import subprocess
import sys
import threading

env, inputs = marshal.load(sys.stdin.buffer)
for path, dev, ino in inputs:
    try:
        info = os.stat(path)
    except OSError:
        info = None
    if not info or (info.st_dev, info.st_ino) != (dev, ino):
        os.write(1, b"!" + path)
        sys.exit(1)


def ends_with_ak():
    # `fails` holds the pipe's other end, so this returns once its ak is gone, however it was
    # killed: a check that waits for what never comes would run on for good.
    os.read(int(sys.argv[1]), 1)
    os.killpg(0, 9)


threading.Thread(target=ends_with_ak, daemon=True).start()
status = subprocess.call(sys.argv[3:], cwd=sys.argv[2], env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if status >= 0:
    os.write(1, b"F" if status else b"P")
"""


def _check_env(tree, env):
    entries = {}
    for key, value in env.items():
        key, value = os.fsencode(key), os.fsencode(value)
        if not key or b"=" in key or b"\0" in key or b"\0" in value or key in entries:
            raise config.Error("invalid environment for a plan check")
        entries[key] = value
    entries.update(dict.fromkeys((b"TMPDIR", b"TMP", b"TEMP"), b"/tmp"))
    bin_dir = tree.parent / "node_modules" / ".bin"
    if bin_dir.is_dir():
        entries[b"PATH"] = entries.get(b"PATH", os.fsencode(os.defpath)) + b":" + os.fsencode(bin_dir)
    return entries


def _alternate(name):
    if name.startswith(b'"'):
        if not re.fullmatch(rb'"(?:[^"\\]|\\(?:[abtnvfr"\\]|[0-3][0-7]{2}))*"', name):
            raise config.Error("invalid quoted Git alternate")
        name = codecs.escape_decode(name[1:-1])[0]
    return os.fsdecode(name)


def _keep_git(tree, directory):
    own = retention.git_directory(tree, follow_links=True, resolve=directory)
    directory(own)
    common = retention.shared_directory(own, resolve=directory)
    pending = [common / "objects"]
    seen = set()
    while pending:
        objects = directory(pending.pop())
        alternates = objects / "info/alternates"
        if objects in seen or not os.path.lexists(alternates):
            continue
        seen.add(objects)
        for line in retention.read_bytes(alternates).split(b"\n"):
            if line and not line.startswith(b"#"):
                store = objects / _alternate(line)
                if os.path.isdir(store):
                    pending.append(store)


def _check_mounts(tree, entries):
    roots = (Path("/tmp"), Path("/var/tmp"))
    targets = {}

    def keep(path, real):
        if real in roots:
            raise config.Error(f"cannot share {real} with a plan check")
        targets[path] = targets[real] = real
        return real

    def directory(path):
        return keep(path, retention.resolved_directory(path))

    checkout = directory(tree)
    if os.path.lexists(checkout / ".git"):
        try:
            _keep_git(checkout, directory)
        except (ValueError, OSError) as exc:
            raise config.Error(f"cannot read Git metadata for {checkout}: {exc}") from None
    modules = tree.parent / "node_modules"
    if modules.is_dir():
        directory(modules)
    if pwd := entries.get(b"PWD"):
        logical = Path(os.fsdecode(pwd))
        if logical.is_absolute() and logical.resolve() == checkout:
            keep(logical, checkout)

    # Check the same names inside the mounts before running Bash. Even when both
    # ends of a link chain survive, losing a link can silently select another tool.
    agent = checkout / os.fsdecode(entries.get(b"SSH_AUTH_SOCK", b""))
    required = set(targets) | {checkout / ".git", agent}
    for name in entries.get(b"PATH", b"").split(b":"):
        required.add(checkout / os.fsdecode(name))
    for name in entries.get(b"GIT_ALTERNATE_OBJECT_DIRECTORIES", b"").split(b":"):
        required.add(checkout / _alternate(name))
    for key in (b"BASH_ENV", b"GIT_INDEX_FILE", b"GIT_CONFIG", b"GIT_CONFIG_GLOBAL",
                b"GIT_CONFIG_SYSTEM", b"GIT_DIR", b"GIT_COMMON_DIR", b"GIT_WORK_TREE",
                b"GIT_OBJECT_DIRECTORY", b"GIT_EXEC_PATH", b"GIT_SHALLOW_FILE", b"GIT_GRAFT_FILE"):
        if name := entries.get(key):
            required.add(checkout / os.fsdecode(name))
    inputs = []
    for path in required:
        try:
            info = path.stat()
        except OSError:
            continue
        if path == agent and stat.S_ISSOCK(info.st_mode):
            keep(path, path.resolve(strict=True))
        inputs.append((os.fsencode(path), info.st_dev, info.st_ino))

    # Recreate just the names the tmpfs hides, never their containing directories.
    args = [arg for root in roots for arg in ("--tmpfs", root)]
    for path, real in targets.items():
        if ".." in path.parts or not any(root in path.parents for root in roots):
            continue
        if targets.keys().isdisjoint(path.parents):
            args.extend(["--bind" if path == real else "--symlink", real, path])
    # Root's files show another owner in here, and ssh refuses to start on such a drop-in.
    if (drop_ins := Path("/etc/ssh/ssh_config.d")).is_dir():
        args.extend(["--tmpfs", drop_ins])
    return args, inputs


def _wait_check(proc):
    # Popen.wait substitutes zero if another waiter already collected the status.
    deadline = time.monotonic() + CHECK_LIMIT
    while True:
        pid, status = os.waitpid(proc.pid, os.WNOHANG)
        if pid:
            proc.returncode = os.waitstatus_to_exitcode(status)
            return proc.returncode
        left = deadline - time.monotonic()
        if left <= 0:
            raise config.Error(f"this check did not finish within {CHECK_LIMIT} s; "
                               "an unfinished check proves nothing")
        time.sleep(min(left, 0.02))


def fails(tree, cmd, env):
    """Whether `cmd` fails in `tree`; one that does not finish within CHECK_LIMIT is an error."""
    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise config.Error("plan checks need default SIGCHLD handling to read the command's exit status")
    proc = None

    def spawn():
        nonlocal proc
        bwrap = box._ours("bwrap")
        if not bwrap or not sys.executable:
            raise config.Error("plan checks need bwrap and Python")
        cwd = tree.absolute()
        entries = _check_env(cwd, env)
        mounts, inputs = _check_mounts(cwd, entries)
        # A signal on the main thread could interrupt allocation before we own the fd.
        output = os.memfd_create("plan-verdict")
        files.callback(os.close, output)
        gone, held = os.pipe()
        files.callback(os.close, held)
        args = [bwrap, "--dev-bind", "/", "/", *mounts, "--", sys.executable, "-I", "-S", "-c",
                _CHECK, str(gone), cwd, "bash", "-c", cmd]
        with os.fdopen(gone), os.fdopen(os.memfd_create("plan-env"), "w+b") as source:
            marshal.dump((entries, inputs), source)
            source.seek(0)
            proc = subprocess.Popen(args, cwd="/", env={}, stdin=source, stdout=output,
                                    stderr=subprocess.DEVNULL, start_new_session=True,
                                    pass_fds=(gone,))
        return output

    def stop():
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()

    # Even a cancellation raised inside another handler must break the wait.
    # Defer it only during cleanup, including submission to the worker.
    handlers = {}
    interrupted = None
    cleaning = False

    def cancel(signum, frame):
        nonlocal interrupted
        try:
            handlers[signum](signum, frame)
        except (KeyboardInterrupt, SystemExit) as exc:
            interrupted = interrupted or exc
            if not cleaning:
                raise

    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            handler = signal.getsignal(sig)
            if callable(handler) and threading.current_thread() is threading.main_thread():
                handlers[sig] = handler
                signal.signal(sig, cancel)
        with ExitStack() as files, ThreadPoolExecutor(1) as pool:
            # submit can queue work before registering the new thread for shutdown.
            pool.submit(lambda: None).result()
            try:
                output = pool.submit(spawn).result()
                status = _wait_check(proc)
                verdict = os.pread(output, 4096, 0)
                if verdict.startswith(b"!"):
                    raise config.Error(f"private temporary storage would hide plan input {os.fsdecode(verdict[1:])}")
                if status != 0 or verdict not in (b"P", b"F"):
                    raise config.Error("the plan check launcher did not return a valid result")
                return verdict == b"F"
            finally:
                cleaning = True
                pool.submit(stop).result()
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, subprocess.SubprocessError) as exc:
        raise config.Error(f"cannot run the plan check: {exc}") from None
    finally:
        for sig, handler in handlers.items():
            if signal.getsignal(sig) is cancel:  # SIGTERM's handler can leave it ignored
                signal.signal(sig, handler)
        if interrupted is not None:
            raise interrupted


# a check naming one test by a plain path relative to its checkout: a tool run on that path
# alone, or a leading guard on it, whatever runs after its `&&`; words parted by any spaces
_TEST_PATH = r"\w[\w.-]*(?:/\w[\w.-]*)+"
NAMED_TEST = re.compile(rf"test +-[ef] +({_TEST_PATH})(?: +&& +.+)?|\w[\w.+-]* +({_TEST_PATH})",
                        re.ASCII)
# a check that fails for certain without the test it starts on: another tool may do without it (a
# target `make` builds, a name `node` completes), as may a line that goes on but by `&&`, a guard
# with an `-o`, or an interpreter whose own words can write the file (`>`, `$(...)`)
NEEDS_TEST = re.compile(rf"(?:test +-[ef] +({_TEST_PATH})|(?:python3|bash|sh) +({_TEST_PATH})"
                        r"(?: [^;|&<>$]*)?)(?: *&&[^;|&]+)*", re.ASCII)
# fixed words: what the check named was seen only as missing, never as new
NEW_TEST = ("This check's checkout lacked its test path. If the test is new, consider ak plan "
            "check with a temporary behavior probe, or extend existing coverage. Keep all "
            "required protection.")


def lacks(tree, check, shape=NAMED_TEST):
    """Whether the checkout `tree`, as it is (sparse or whole), lacks the test `check` names
    (`shape`, `prompts.test_named`), by lstat from its top down: a missing step lacks
    it; a link, a parent that is no directory or a step nothing can look at leaves it unknown."""
    from . import prompts       # here, not at the top: it imports this module
    found = shape.fullmatch(check)
    if not (found and prompts.test_named(path := found[1] or found[2])):
        return False
    at = tree
    for part in path.split("/"):
        try:
            if not stat.S_ISDIR(os.lstat(at).st_mode):
                return False
            os.lstat(at := at / part)
        except FileNotFoundError:
            return True
        except OSError:
            return False
    return False


@contextmanager
def focused_check(repo, check):
    with default_branch(repo) as (commit, env, checkout):
        base = commit.split()[0]
        # declared_at overlays its environment, so explicitly drop variables git_env removed.
        overrides = {**dict.fromkeys(os.environ.keys() - env.keys()), **env}
        suite = gitcall.declared_at(repo, base, "tests", env=overrides)
        if gitcall.is_suite(check, suite):
            raise config.Error(f"this check is {repo.name}'s whole-suite `tests:` command, which "
                               "ak runs on every PR. Write a focused check for this deliverable instead.")
        yield base, env, checkout


# a list line with a box, however it is spelled: `- [ ]`, `* [X]`, `1.  [done]` -- any
# bracket opening an item, a link's `[text](url)` aside
BOX = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*\[[^\]\n]*\](?!\()")
# what marks a line `ak plan` wrote, however its spacing was changed by hand since
WRITTEN = re.compile(r"\bcheck\s*:|·\s*written\b|·\s*your\s+eye\b|·\s*done\b", re.I)
# the done a check line's proof stamps: the commit its check passed on
PASSED_ON = re.compile(rf"{COMMIT}(?: |$)")


def is_open(line):
    """A box line that does not read as done.  Done is `- [x] ` and then either a check line
    `ak plan` wrote with the commit its check passed on, or a hand-kept line with none of its
    fields; an eye line is done however it is ticked (`EYE`); every other
    box -- unticked, ticked by hand past its proof, or spelled any other way -- is open, since
    nothing proved it.  A line with no box is no plan line."""
    line = line.strip()
    found = LINE.match(line)
    if found:
        return found["check"] is not None and (found["mark"] != "x"
                                               or not PASSED_ON.match(found["done"] or ""))
    if line.startswith("- [x] ") and not WRITTEN.search(line):
        return False
    return bool(BOX.match(line))


def handed_off(line):
    """An open line deferred to a fix run, as review follow-ups were once written: the next
    verification takes it out of its plan before it checks anything (`_verify_held`), whatever
    became of that run, whose record holds the follow-up -- such lines held a seat open with
    nothing of its own to do (18 Nov 2026).  Ticked, it stays, a run's work (`outcomes`)."""
    found = LINE.match(line.strip())
    return bool(found and found["deferred"]) and is_open(line)


def undone(line, found):
    """The stripped line without its trailing done field: the one `LINE` parsed, never a
    ` · done ` that a check command itself holds."""
    return line[:found.start("done") - len(" · done ")] if found["done"] is not None else line


def identity(line):
    """A check line's own words -- outcome, check, project, when written -- without its box
    and done field, which a tick changes; None for any other line."""
    found = LINE.match(line.strip())
    return undone(line.strip(), found)[6:] if found and found["check"] else None


def link(found):
    """The words a run names the parsed line it serves by (`plan_line`): its outcome and when
    it was written, which `ak plan check` keeps when it replaces the check."""
    return f"{found['what']} · written {found['when']}"


def link_outcome(plan_line):
    """The one-sentence outcome from a run's `plan_line`, without its written timestamp."""
    if not isinstance(plan_line, str):
        return ""
    return LINK_WRITTEN.sub("", plan_line.rstrip()).strip()


def _matching_lines(name, checks, repo):
    """A bare project label can stand in only until a checkout is known for that check."""
    def bare(project):
        # A basename may contain a literal '#', and a home path can have no slash.
        shown, _, written = project.rpartition("#")
        return "/" not in project and not (shown.startswith("~") and re.fullmatch(COMMIT, written))

    @cache
    def checkout(project):
        return place(name, project)

    def common(path):
        return gitcall.common_dir(path, env=gitcall.project_env(path))

    def belongs(path):
        try:
            return path.samefile(repo) or common(path).samefile(common(repo))
        except (OSError, RuntimeError, ValueError, config.Error):
            return False

    lines = open_lines(name)
    for line in map(LINE.match, lines):
        check = line["check"].strip()
        if check not in checks:
            continue
        project = line["project"]
        if repo is None:
            yield line
        elif bare(project):
            if not any(checkout(other["project"]) for other in map(LINE.match, lines)
                       if other["check"].strip() == check):
                yield line
        elif (path := checkout(project)) and belongs(path):
            yield line


def served_line(name, commands, exclude=(), repo=None):
    return served_match(name, commands, exclude, repo)[0]


def served_match(name, commands, exclude=(), repo=None):
    """The first free matching open line on `repo`, or the first taken match if none is free.

    Return its link and check together. Without a checkout, match by command alone.
    """
    taken = None
    for line in _matching_lines(name, task.bare_commands(commands), repo):
        found = link(line), line["check"].strip()
        if found[0] not in exclude:
            return found
        taken = taken or found
    return taken or (None, None)


def finished(name):
    """The words of the plan's last done line where the plan holds done work and no open line,
    nor owes the done check a plan with every line done owes (`done_check.owed`): the
    seat's work is done, which ak reads here and nobody declares.  None for no plan, one with
    nothing done, one still owing a line or its check, or one nothing can read."""
    from . import done_check    # here, not at the top: it reads the plan through this module
    try:
        text = lines(name)
    except config.Error:
        return None
    if any(is_open(line) for line in text):
        return None
    done = _done(text)
    return done[-1] if done and not done_check.owed(name, text) else None


def _done(text):
    """The words of each done line of a plan's `text`, in order."""
    done = [line.strip() for line in text if BOX.match(line) and not is_open(line)]
    return [found["what"] if found else line.partition("] ")[2]
            for line, found in ((line, LINE.match(line)) for line in done)]


def outcomes(name, runs=True):
    """The plan's done work, independent of order, repetition, checks and renewed proof stamps;
    without `runs`, a fix run's, by its deferred mark, count too: every line ticked.

    An open line is no done work yet. Keep format knowledge here: old eye lines and hand-kept
    outcomes count as work too.
    """
    result = []
    for line in lines(name):
        line = line.strip()
        found = LINE.match(line)
        if found and (is_open(line) or runs and found["deferred"]):
            continue        # not done, or a fix run's
        if found:
            result.append((found["project"], found["what"]))
        elif line.startswith("- [x] ") and not is_open(line):
            result.append(("", line[6:]))
    return sorted(set(result))


def verify(name):
    """Take the open deferred lines out of the plan (`handed_off`), then run its open check
    lines on their project's default branch: each that passes is ticked, naming that commit,
    each check from a clean checkout of it.  The results are written onto the plan as it
    reads after the checks, each onto its own line however another listing ticked it
    meanwhile, so a line added meanwhile stays and these results are the ones the open lines
    are counted from.  Then, where it checked every line, what deliveries left owed meanwhile
    (`settle`).  Returns the plan's open lines its own verification left."""
    with verifying(name):
        left, whole = _verify_held(name)
    if whole:
        settle(name)
    return left


def verify_delivered(name):
    """`verify` for a run that just delivered, never waiting for another process's: the
    delivery counts itself owed a verification begun after it, which it runs where none runs
    (`settle`), and which the one verifying runs once it lets go, every open line on main as
    it is by then.  Delivered runs once waited for the lock in their
    endings, their follow-ups not handed on and their memory held: 14 behind one verification
    of 81 lines, the oldest for 81 minutes (6 Nov 2026)."""
    with held(name) as current:
        _owe(current, 1)
    settle(name)


def settle(name):
    """Verify every open line again while a delivery is owed a verification begun after it,
    unless another process verifies: that one settles once it lets go.  Every process asks
    once it lets go of the lock, and a delivery once it counted itself owed, so none is left
    owed with nobody verifying.  A verifier that dies, errors or could not check a line leaves
    it to the next delivery or `ak plan`, either verifying every line on main as it is by then:
    trying again at once would only repeat what failed."""
    while True:
        with held(name) as current:
            if not _owed(current):
                return
        with verifying(name, wait=False) as mine:
            if not (mine and _verify_held(name)[1]):
                return


def _owed(current):
    """How many deliveries are owed a verification of the seat's plan begun after them, under
    its lock (`held`).  A count, not a mark: a verification that checked every line takes off
    only those it read as it began, so one counted while it checked stays owed."""
    try:
        return int(config.seat_file("unverified", current).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0


def _owe(current, more):
    """Count `more` deliveries owed -- fewer, for a verification that checked them -- under the
    plan's lock (`held`); the file goes with the last.  Written whole, so a process killed
    meanwhile never leaves a count nothing reads."""
    path, left = config.seat_file("unverified", current), _owed(current) + more
    if left > 0:
        fresh = path.with_name(path.name + ".new")
        fresh.write_text(f"{left}\n", encoding="utf-8")
        fresh.replace(path)
    else:
        path.unlink(missing_ok=True)


def _verify_held(name):
    """`verify` under the lock: (the plan's open lines it left, whether each line it took in
    had a verdict)."""
    checks = {}
    with held(name) as current:
        present = lines(current)
        # taken out first: a fetch or check failing below keeps none
        snapshot = [line for line in present if not handed_off(line)]
        if snapshot != present:
            write(current, snapshot)
        # read as it begins, before it fetches: main then holds each delivery counted so far
        counted = _owed(current)
    for line in snapshot:
        found = LINE.match(line.strip())
        if found and found["check"] and is_open(line):
            # lines alike are one check, run once: its result is every one of theirs
            checks.setdefault(found["project"], {})[identity(line)] = found
    results, passing, whole = {}, {}, True
    for project_, group in checks.items():
        repo = place(name, project_)
        if repo is None:
            whole = False       # not on this host: what deliveries are owed is still owed
            continue
        written = project_.rpartition("#")[2] if "#" in project_ else None
        with default_branch(repo) as (commit, env, checkout):
            lacking = ()    # the lines needing a test that commit lacks: they fail on it unrun
            for bare, found in group.items():
                # a verdict is its check's exit alone: without a checkout, a tree proven the
                # line's repository or a finished check the line has none, and deliveries stay owed
                passed = False if bare in lacking else None
                try:
                    if passed is None:
                        with checkout() as tree:     # its own: never another check's leftovers
                            # the repository the line recorded, in the very tree it runs in
                            if not written or holds(tree, written, "HEAD"):
                                # looked for once: a plan of 42 lines whose tests were still to be
                                # written took 42 checkouts, over a minute a listing (22 Dec 2026)
                                lacking = lacking or {line for line, other in group.items()
                                                      if lacks(tree, other["check"], NEEDS_TEST)}
                                passed = (bare not in lacking
                                          and not fails(tree, found["check"], env))
                except config.Error:
                    passed = None
                whole = whole and passed is not None
                results[bare] = ticked(f"- [ ] {bare}", commit if passed else None)
                if passed:
                    passing[bare] = (repo, found, commit)
    # the checks ran outside the lock; the write-back reads the plan again inside it
    with held(name) as current:
        present = lines(current)
        text = [results.get(identity(line), line) for line in present]
        # only onto the plan it checked: one that lost those lines is never written over,
        # let alone with an empty plan
        if any(identity(line) in results for line in present):
            write(current, text)
        # only lines ticked here: one replaced while its check ran was never ticked
        ticks = [passing[bare] for bare in map(identity, present) if bare in passing]
        if counted and whole:
            _owe(current, -counted)     # those it read as it began are checked
    for repo, found, commit in ticks:
        retire(repo, found, commit)
    return [line.strip() for line in text if is_open(line)], whole


def retire(repo, found, commit):
    """End each run that only repeats a line just ticked on `commit`: one queued in the line's
    repository with the line's check as its follow-up's, that never held a slot
    (`slot_started_at`, which a requeue keeps), so never started -- it would keep its seat
    working until a slot frees, hours in a busy queue.  It ends as `ak run stop` ends one
    (`stop.end`); a run that started hands in not-needed."""
    from . import record, stop       # here, not at the top: the loop is heavy for a seat's small verb

    def repeats(state):
        return (state.get("state") == "queued" and state.get("slot_waiting")
                and not state.get("slot_started_at") and state.get("repo") == str(repo.resolve())
                and ((state.get("followup") or {}).get("check") or "").strip()
                == found["check"].strip())

    why = f"plan line \"{found['what']}\" ticked on {commit}: its check passes there"
    for directory, state in record.matching(lambda item: item.get("state") == "queued"):
        if repeats(state):
            stop.end(directory, keep=False, why=why, only_if=repeats)


def compose(what, proof, where, stamp, base):
    """An open line as `add` writes it."""
    return f"- [ ] {what} · {proof} · {where} · written {stamp}" + (f" on {base}" if base else "")


def add(name, what, check, repo=None, advise=False):
    """Append an open line to the seat's plan, on the project `repo` or the seat's own, or keep
    the open line that already holds this check in this project, the seat's own.  With
    `advise`, as `ak plan add` prints it: a new open line whose check named a test its checkout
    lacked just before the check ran (`lacks`) comes with `NEW_TEST` under it."""
    what = " ".join(what.split())
    if not what or "·" in what:
        raise config.Error("an outcome is plain words without `·`")
    repo = Path(repo) if repo else project_of(name)
    check = one_command(check)
    repo = checked_checkout(check, repo)
    from . import retire
    retire.vet_check(repo, check)
    passed = None
    with focused_check(repo, check) as (base, env, checkout), checkout() as tree:
        lacked = advise and lacks(tree, check)
        failing, found = fails(tree, check, env), root(tree)
    if not failing:
        # The owner, 26 Oct 2026: in a turn whose own ssh reached the live host, work done
        # there proves itself, so a check already passing is written done on that commit
        # and a job finished in that one turn reads `done`.
        if not guard.reached_live(name):
            raise config.Error(f"this check already passes on {repo.name}'s default "
                               "branch, so it proves nothing; write one that fails until "
                               "the work is done")
        passed, base = base, None
    where = named(repo, found)
    if "·" in where:
        raise config.Error(f"{where}: a project a line names holds no `·`")
    proof = f"check: `{check}`"
    with held(name) as current:
        text = lines(current)
        for index, old in enumerate(text):
            parsed = LINE.match(old.strip())
            if (parsed and is_open(old) and parsed["check"] == check
                    and parsed["project"] == where):
                # the open line already holding this check here is kept, the seat's own
                kept = ticked(compose(parsed["what"], proof, where, parsed["when"],
                                       parsed["base"]), passed)
                if kept != old.strip():
                    write(current, [*text[:index], kept, *text[index + 1:]])
                return kept
        # a run serves a line by its words and minute (`link`): the same words, for another project
        # say, go under the next one free
        now, taken = time.time(), {link(found) for old in text if (found := LINE.match(old.strip()))}
        while link({"what": what, "when": (stamp := time.strftime(STAMP, time.localtime(now)))}) in taken:
            now += 60
        line = ticked(compose(what, proof, where, stamp, base), passed)
        write(current, [*text, line])
    return f"{line}\n{NEW_TEST}" if lacked and failing else line


def ticked(line, commit):
    """An open `line` ticked as passing on `commit`; as it is without one."""
    return f"- [x] {line[6:]} · done {commit}" if commit else line


def one_command(check):
    check = check.strip()
    if len(check.splitlines()) != 1 or "`" in check:
        raise config.Error("a check is one shell command without backticks or line breaks")
    return check


def checked_checkout(check, repo):
    """Return the resolved checkout after guarding both its given and resolved paths. A check runs
    in a clean checkout of the default branch, and one that goes to `repo` tests what that
    checkout holds instead (uncommitted work, or ak's install behind main).  It reads text, not
    the shell: the path is looked for as written from `/`, `~`, `$HOME` or `${HOME}`, with every
    quote and backslash dropped from both, so any quoting of it is found and a longer name that
    starts with it (`acme-old`) is refused too.  A path the check builds as it runs (a variable,
    `..`, a link) is not seen."""
    home, paths = Path.home(), set()
    resolved = repo.resolve()
    for path in {repo, resolved}:
        paths.add(str(path))
        for top in {home, home.resolve()}:
            if path.is_relative_to(top):
                paths |= {f"{lead}/{path.relative_to(top)}" for lead in ("~", "$HOME", "${HOME}")}
    drop = re.compile(r"[\"'\\]")
    if any(drop.sub("", path) in drop.sub("", check) for path in paths):
        shown = min(sorted(paths), key=len)
        raise config.Error(f"this check holds {shown}, the path of the project's checkout, but a "
                           "check runs in a clean checkout of its default branch: name paths "
                           "relative to the repository, as in `python3 tests/test_x.py`")
    return resolved


def numbered(text, number):
    """Where plan line `number`, as `ak plan` lists them, is in the plan's `text`."""
    listed = [at for at, line in enumerate(text) if line.lstrip().startswith("- [")]
    if not 1 <= number <= len(listed):
        raise config.Error(f"no plan line {number}; `ak plan` lists them")
    return listed[number - 1]


def recheck(name, number, check):
    """Put `check` in place of plan line `number`'s check, the line open again until it
    passes, and the seat's own.  It must fail where the line's check did: on the
    commit the line names -- the code before the work, however long ago the work landed.  A
    line from before lines named one takes it unproven, as it reads: nothing recorded where
    its check failed, and a missing proof never blocks (the owner, 7 Oct)."""
    check = one_command(check)
    with held(name) as current:
        text = lines(current)
        line = text[numbered(text, number)].strip()
    found = LINE.match(line)
    if not (found and found["check"]):
        raise config.Error("only a check line takes another check")
    repo = place(name, found["project"])
    if repo:
        repo = checked_checkout(check, repo)
        with focused_check(repo, check) as (_, env, checkout):
            if found["base"]:
                with checkout(found["base"]) as tree:
                    if not fails(tree, check, env):
                        raise config.Error(f"this check already passes on {found['base']}, the commit "
                                           f"line {number} names, so it proves nothing; write one "
                                           "that fails until the work is done")
    elif found["base"]:
        raise config.Error(f"this host has no checkout of {found['project']}")
    # the line as it reads, open, the seat's own, with only its check changed
    new = compose(found["what"], f"check: `{check}`", found["project"], found["when"], found["base"])
    with held(name) as current:
        text = lines(current)
        same = [at for at, old in enumerate(text) if old.strip() == line]
        if not same:
            raise config.Error(f"plan line {number} changed while its new check ran; "
                               "run `ak plan check` again")
        text[same[0]] = text[same[0]][:len(text[same[0]]) - len(text[same[0]].lstrip())] + new
        write(current, text)
        seats = names(current)
    if check != found["check"]:     # its own check again gives the line nothing new
        history.rewrote(seats, link(found))
    return new


def main(argv):
    if command_help.show("plan", argv):
        return 0
    name = seat()
    if not argv:
        verify(name)
        text = lines(name)
        listed = [line.strip() for line in text if line.lstrip().startswith("- [")]
        number_width = max(2, len(str(len(listed))))
        room = max(1, terminal.width() - number_width - 2)
        for number, line in enumerate(listed, 1):
            wrapped = terminal.wrap(line, room)
            print(terminal.table_row([str(number), wrapped[0]], [number_width, room], right=(0,)))
            for continuation in wrapped[1:]:
                print(" " * (number_width + 2) + continuation)
        from . import done_check    # here, not at the top: it reads the plan through this module
        if note := done_check.asks_line(name):
            print(note)
        if done_check.owed(name, text, automatic=True) and done_check.main([name]):
            print("Build what is missing, or ask your owner whether to drop it. Where a gap is none, "
                  "say here what you ran that shows it: the next check weighs that. The check opens "
                  "each screen itself: `ak orch look FILE` keeps only what it cannot open, such "
                  "as the drawing your owner picked.")
        return 0
    if argv[0] == "add" and len(argv) in (4, 6):
        usage = command_help.COMMANDS["plan"][0]
        options = {}
        for flag, value in zip(argv[2::2], argv[3::2]):
            if (flag not in ("--check", "--repo") or flag in options
                    or not value or value.startswith("--")):
                raise config.Error(usage)
            options[flag] = value
        if "--check" not in options:
            raise config.Error(usage)
        repo = None
        if "--repo" in options:
            raw = options["--repo"]
            try:
                repo = Path(raw).expanduser().absolute()
                if not (repo / ".git").exists():
                    raise config.Error(f"{repo} is not a git checkout")
            except (OSError, RuntimeError) as exc:
                raise config.Error(f"{raw}: {exc}") from None
        print(add(name, argv[1], options["--check"], repo=repo, advise=True))
        from . import done_check
        if note := done_check.asks_line(name, start=True):
            print(note)
        return 0
    if argv[0] == "check" and len(argv) == 3 and argv[1].isdigit():
        print(recheck(name, int(argv[1]), argv[2]))
        return 0
    raise config.Error(command_help.COMMANDS["plan"][0])
