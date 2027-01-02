"""What collection may remove: the planner, sweep and their schedule.

Retention supplies the ownership proofs and deletion primitives; harness plugins
supply their temporary-folder rules.
"""

from collections import Counter
from contextlib import ExitStack, nullcontext, suppress
import ctypes
from datetime import datetime
import errno
import fcntl
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import stat
import struct
import subprocess
import sys
import time

from . import (activity, command_help, config, deliver, file_blocks, gitcall, handback, host, job as jobs,
               land, look, macbridge, notify, orch, owner, proc_snapshot, readings, record,
               retention, run, stop, terminal, transitions, turns, watch, worktrees)
from .harness import (conversation_stores, end_conversation, idle_conversations,
                      load as harness_plugin, recorded_conversations)

GC_INTERVAL = 86400             # background retention inspects old state at most once a day
HOUSEKEEPING_INTERVAL = 3600    # retention runs at most once an hour while the disk is full (`gc_due`)
PACK_COMMANDS = (
    ("repack", "-a", "-d", "-l", "--cruft", "--cruft-expiration=2.weeks.ago"),
    ("prune", "--expire=2.weeks.ago"),
    ("commit-graph", "write", "--reachable", "--changed-paths"),
)
GC_LOG_LIMIT = 1024 * 1024      # retain two bounded automatic-collection logs
GC_AGE = 7 * 86400              # failed/blocked/stopped checkouts, finished jobs, the status window
RUN_DIR_AGE = 30 * 86400        # a run directory whose session is gone is removed whole after this
TMP_BASE = Path("/tmp")         # seats and hand-run tools leave RAM-disk files nobody removes
VAR_TMP_BASE = Path("/var/tmp")  # a repository's TMPDIR is swept only directly under here
TMP_AGE = 2 * 86400             # minimum idle time for a whole temporary entry
DISK_LIMIT = 85                 # pressure shortens retention, never below one day
DISK_FLOOR_MB = 5 * 1024        # room new work needs on a disk past it, however little an hour took
TEST_UNIT_AGE = 86400           # no suite runs a day: a test-slice unit this old was left
ENDED_LOGIN_AGE = 86400         # what a login still runs a day after it ended was forgotten
SPACE_ERRNOS = frozenset(code for code in (errno.ENOSPC, getattr(errno, "EDQUOT", None))
                         if code is not None)


def disk_pressure():
    """(percent used, limit) when the disk holding ~/.agentkit is over the limit, else None.

    $AGENTKIT_GC_DISK_PERCENT moves the limit, which is how the smoke suite gets a full disk.
    """
    raw = os.environ.get("AGENTKIT_GC_DISK_PERCENT")
    try:
        limit = float(raw) if raw not in (None, "") else float(DISK_LIMIT)
    except ValueError:
        limit = float(DISK_LIMIT)
    disk = host.disk_use(config.HOME if config.HOME.exists() else Path.home())
    if disk is None:
        return None
    used, size = disk
    pct = 100.0 * used / size if size else 0.0
    return (pct, limit) if pct > limit else None


def disk_short():
    """(free, needs) in MiB while the disk, full enough to be cleared every hour (`gc_due`), has
    less room than two bad hours of work take (`readings.disk_hour`), the one until it is next
    cleared and the one that may take, or than `DISK_FLOOR_MB`; else None.  On 28 Dec 2026 work
    filled a disk to its end: the write that failed broke its file system, and ak stood still for
    five hours."""
    disk = host.disk_use(config.HOME) if disk_pressure() else None
    if disk is None:
        return None
    free, needs = disk[1] - disk[0], max(DISK_FLOOR_MB, 2 * readings.disk_hour(time.time()))
    return (free, needs) if free < needs else None


def collectible_worktree(directory, state, *, allow_missing=True):
    """Only this run's registered checkout, with its delivered commit and no unique files."""
    repo, value = state.get("repo"), state.get("worktree")
    if (not isinstance(repo, str) or not isinstance(value, str)
            or not repo or not value or Path(value) != config.WT / directory.name):
        return False
    wt = Path(value)
    if not retention.safe(Path(repo)) or not retention.safe(config.WT):
        return False
    if allow_missing and not retention.present(wt):
        return not wt.is_symlink()      # already cleaned; the history can still be compressed
    return retention.clean_worktree(Path(repo), wt, state, gitcall.JUNK)


def collect_seat_file(path, now, *, remove=False):
    """Return the gone seat's name if its file can go, holding any lock through removal.

    Taking a lock leaves its mtime unchanged. Even a day-old file can have a writer
    still finishing after the seat's record went away.
    """
    owner = config.seat_file_owner(path)
    if not owner or not retention.safe(path):
        return None
    name = owner[1]
    record = config.session_path(name)
    info = path.lstat()
    if (retention.present(record) or not stat.S_ISREG(info.st_mode)
            or not retention.expired(info.st_mtime, now, retention.EPHEMERAL_AGE)):
        return None
    with ExitStack() as locks:
        def lock(file, flags):
            fd = os.open(file, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            locks.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd

        if path.suffix in config.SEAT_LOCK_SUFFIXES:
            # Writers open for append. A restrictive umask can leave only write permission.
            mode = os.O_WRONLY if info.st_mode & stat.S_IWUSR else os.O_RDONLY
            fd = lock(path, mode)
            if not os.path.samestat(info, os.fstat(fd)):
                return None
        if remove:
            # orch.rename can move a held verification lock over this file.
            # Hold its state lock from the identity check through the unlink.
            lock(watch.state_lock_path(), os.O_WRONLY | os.O_CREAT)
            current = path.lstat()
            if (not os.path.samestat(info, current) or current.st_mtime_ns != info.st_mtime_ns
                    or retention.present(record)):
                return None
            path.unlink()
        return name


def stale_seat_files(now):
    """Every `<kind>-<name>.*` state file of a seat that is gone, a day after its last write.

    Gone is no record and no tmux session under the name, and no run of that name still
    going, nor run or job waiting to be handed back: the stop mark is what that hand-back reads.
    A seat tmux lost, or one `orch.sweep` retired, leaves these behind the way a stop no
    longer does, and 87 of them sat on the host for 36 seats that no longer existed.
    """
    if not retention.safe(config.STATE):
        return []
    try:
        held = {config.normalize_session(s["name"]) for s in orch.sessions()}
    except (config.Error, OSError, TypeError, ValueError, KeyError):
        return []                # a tmux that cannot be asked is no proof of absence
    for directory in retention.children(config.RUNS):
        state = retention.read_json(directory / "run.json")
        if state and (transitions.unfinished(state) or state.get("handback_pending")):
            try:
                held.add(transitions.launched_session(state))
            except config.Error:
                pass
    held.update(jobs.pending_handbacks(planning=True))
    found = []
    for path in retention.children(config.STATE):
        try:
            name = collect_seat_file(path, now)
        except (config.Error, OSError):
            continue
        if name and name not in held:
            found.append({"action": "remove", "kind": "seat-file", "path": str(path),
                          "why": f"seat {name} is gone"})
    return found


def model_report_stale(path):
    # a report's name may carry its call's moment after its conversation, whose id has no dot
    return (retention.safe(path) and path.is_file()
            and path.name.partition("-")[2].split(".")[0] not in {
                conversation
                for _, seat in config.seat_files("session", retention.children(config.STATE))
                for conversation in recorded_conversations(retention.read_json(seat) or {})})


def stale_model_reports():
    for path in retention.children(config.STATE):
        # what a status render reports of its conversation: its model and its limits
        if (path.match("model-*.json") or path.match("limits-*.json")) and model_report_stale(path):
            yield {"action": "remove", "kind": "model-report", "path": str(path),
                   "why": "no seat names this conversation"}


def tmp_protected(name):
    """Dot entries, tmux sockets and systemd-private directories: never the collector's."""
    return (name.startswith(".") or name.startswith("tmux-")
            or name.startswith("systemd-private-"))


def tmp_hidden_processes(pids):
    """Inspect hidden handles with existing noninteractive sudo; never delete as root."""
    try:
        probe = subprocess.run(["sudo", "-n", "/usr/bin/python3", "-I", "-S", "-B",
                                proc_snapshot.__file__, *map(str, pids)],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True, timeout=10)
        if probe.returncode:
            return None
        inspected, hidden = json.loads(probe.stdout)
        return None if hidden else {int(pid): row for pid, row in inspected.items()}
    except (OSError, ValueError, TypeError, AttributeError, subprocess.TimeoutExpired):
        return None


def tmp_processes():
    """Paths and identities from every user's processes, or no proof /tmp is idle.

    Unlike exited pids and kernel threads, hidden foreign processes may hold our
    files. Ask the read-only inspector rather than ignoring them or giving up at pid 1.
    """
    try:
        table, hidden = proc_snapshot.collect(retention.process_dirs())
        if hidden:
            inspected = tmp_hidden_processes(list(hidden))
            if inspected is None:
                return None, None
            table.update(inspected)
        return {path for row in table.values() for path in row["paths"]}, table
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None, None


def tmp_listdir(path):
    """Sorted names in that directory, its atime unchanged when possible.

    /tmp itself is root's, so O_NOATIME refuses it; its own atime is evidence
    for nobody, and the entries' modification/change times determine age. Raises
    OSError when the directory cannot be listed at all.
    """
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        if hasattr(os, "O_NOATIME"):
            flags |= os.O_NOATIME
        fd = os.open(path, flags)
    except OSError:
        return sorted(os.listdir(path))
    try:
        return sorted(os.listdir(fd))
    finally:
        os.close(fd)


def tmp_changed(info):
    """When that entry last changed.

    A file or link counts its inode change too: a restored mtime (tar) backdates it.  A
    directory counts its modification alone: systemd-tmpfiles-clean puts every directory's
    times back after its daily pass, moving its change time, while an entry added, removed
    or renamed inside moves its modification time anyway.
    """
    return info.st_mtime if stat.S_ISDIR(info.st_mode) else max(info.st_mtime, info.st_ctime)


def tmp_tree_newest(path, *, observe=None, expected=None, on_identity=None):
    """The newest change of any entry, or None when it is not ours alone to take.

    Ours alone is every entry owned by this user, no link at the top, and no
    socket, fifo or device inside: links inside are unlinked, never traversed,
    and anything else is left for a person.  An unreadable entry, or a
    directory that changes while scanned, is uncertainty, never evidence of age.
    """
    if not retention.safe(path):
        return None
    try:
        info = path.lstat()
        identity = retention._stat_fingerprint(info)
        if expected is not None and identity != expected:
            return None
        newest = tmp_changed(info)
        if on_identity is not None:
            on_identity(identity)
        if observe:
            observe(path, info)
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        return newest
    dirs = [(path, info)]
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            names = tmp_listdir(current)
        except OSError:
            return None
        for name in names:
            child = current / name
            try:
                info = child.lstat()
            except OSError:
                return None
            if info.st_uid != os.getuid():
                return None
            if observe:
                observe(child, info)
            newest = max(newest, tmp_changed(info))
            if stat.S_ISLNK(info.st_mode):
                continue
            if not retention.safe(child):
                return None
            if stat.S_ISDIR(info.st_mode):
                dirs.append((child, info))
                stack.append(child)
    for directory, before in dirs:
        try:
            after = directory.lstat()
        except OSError:
            return None
        if retention._stat_fingerprint(after) != retention._stat_fingerprint(before):
            return None
    return newest


def untouched(path, now, paths, age, *, observe=None, expected=None, on_identity=None):
    """Why that entry goes, or None when it stays: ours alone (`tmp_tree_newest`), nothing in
    it changed for `age`, and held by nobody."""
    if retention.busy(path, paths):
        return None
    newest = tmp_tree_newest(path, observe=observe, expected=expected, on_identity=on_identity)
    if newest is None or not retention.expired(newest, now, age):
        return None
    return f"untouched for {int((now - newest) // 86400)} days"


def tmp_entry_stale(path, now, paths, *, observe=None, expected=None, on_identity=None):
    """Why that top-level /tmp entry goes, or None when it stays: untouched for two days, and
    held by nobody, since anything a running process holds stays where it is."""
    return None if tmp_protected(path.name) else untouched(
        path, now, paths, TMP_AGE, observe=observe, expected=expected, on_identity=on_identity)


def tmp_harness_rules(table):
    """Ask each harness once; a hook without a rule owns no temp entry."""
    roots = [config.REPO / "adapters"]
    if override := os.environ.get(config.ADAPTER_DIR_ENV):
        roots.append(Path(override).expanduser())
    names = dict.fromkeys(path.stem for root in roots for path in root.glob("*.sh"))
    return [rule for name in names if (rule := harness_plugin(name).tmp_rule(table))]


def tmp_top_stale(path, now, paths, rules, *, automatic=False, observe=None,
                  expected=None, on_identity=None):
    """Only a harness can claim shared /tmp entries for automatic collection."""
    for rule in rules:
        answer = rule(path, now, paths, observe=observe, expected=expected,
                      on_identity=on_identity)
        if answer is not None:
            return answer
    if automatic and path.parent == TMP_BASE:
        return None, ()
    return tmp_entry_stale(path, now, paths, observe=observe, expected=expected,
                           on_identity=on_identity), ()


def stale_tmp_entries(now, base=None, *, automatic=False):
    """Every stale top-level entry under that base and harness-owned session folder.

    The base is /tmp unless a repository pass names its own TMPDIR. A session
    folder under an entry going whole is not planned twice.
    """
    base = TMP_BASE if base is None else base
    try:
        names = tmp_listdir(base)
    except OSError:
        return []
    if not names:
        return []
    paths, table = tmp_processes()
    if paths is None:
        return []
    rules = tmp_harness_rules(table)
    found, nested = [], []
    for name in names:
        if tmp_protected(name):
            continue
        path = base / name
        identity = []
        why, entries = tmp_top_stale(path, now, paths, rules, automatic=automatic,
                                     on_identity=identity.append)
        if why and identity:
            found.append({"action": "remove", "kind": "tmp-entry", "path": str(path),
                          "why": why, "identity": identity[0]})
        else:
            nested.append(entries)
    for entries in nested:
        found.extend({**item, "tmp": True} for item in entries)
    return found


def repo_tmp_base(value):
    """That TMPDIR as a sweepable base, or None when gc must leave it alone.

    Only the plain case: a canonical path directly under /var/tmp.  Canonical
    means realpath spells it exactly as configured, so no symlink however short
    the chain and no `..`; directly under means its parent is the base itself,
    so /tmp, the base itself and anything nested deeper are all skipped.  The
    parent check runs first and reads nothing.
    """
    if Path(value).parent != VAR_TMP_BASE:
        return None
    try:
        if os.path.realpath(value) != value:
            return None
    except (OSError, ValueError):
        return None
    return Path(value)


def _configured_tmp_entries(now, env, seen):
    repo = env.name.removesuffix(".env")
    if not Path(repo).name or not retention.safe(env) or not env.is_file():
        return
    libc = ctypes.CDLL(None)
    if not hasattr(libc, "inotify_init1"):
        return
    with ExitStack() as stack:
        queue = libc.inotify_init1(os.O_CLOEXEC)
        if queue < 0:
            return
        stack.callback(os.close, queue)
        # Watch before parsing. A same-size edit can share the timestamp tick
        # of the original setting. IN_DONT_FOLLOW | MOVE_SELF | DELETE_SELF |
        # CLOSE_WRITE | ATTRIB | MODIFY.
        if libc.inotify_add_watch(queue, os.fsencode(env), 0x2000c0e) < 0:
            return
        fingerprint = retention.fingerprint(env)
        value = config.repo_env(repo).get("TMPDIR")
        if value is None or value in seen or retention.fingerprint(env) != fingerprint:
            return
        seen.add(value)
        base = repo_tmp_base(value)
        if base is None:
            yield {"action": "skip", "kind": "repo-tmp", "path": value,
                   "why": f"not a canonical path directly under {VAR_TMP_BASE}"}
            return

        # Pin just this directory across its yields. Removing siblings changes
        # its timestamps and link count. Only a move or deletion retires it.
        fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        held = os.fstat(fd)
        if libc.inotify_add_watch(queue, f"/proc/self/fd/{fd}".encode(), 0xc00) < 0:
            return
        changes = select.poll()
        changes.register(queue, select.POLLIN)
        active = True

        def configured(verify=None):
            nonlocal active
            try:
                active = (active and retention.safe(env) and retention.fingerprint(env) == fingerprint
                          and os.path.realpath(base, strict=True) == str(base)
                          and os.path.samestat(base.lstat(), held))
            except (OSError, ValueError):
                active = False
            # Keep both watches armed through the entry's own last lookup.
            return active and (verify is None or verify()) and not changes.poll(0)

        try:
            for item in stale_tmp_entries(now, base):
                if not configured():
                    return
                yield {**item, "guard": configured}
        finally:
            active = False


def stale_repo_tmp_entries(now):
    """Sweep every repository TMPDIR under /var/tmp as in a manual pass.

    A repository's env file under ~/.agentkit/env/ may set TMPDIR, and every run
    of that repository writes its temporary files there.  A canonical path
    directly under /var/tmp is swept entry by entry through the same selection,
    planned as tmp-entry items; the directory itself stays.  Any other value is
    yielded once as a repo-tmp skip and never touched.
    """
    try:
        # tmp_listdir, not glob: the listing leaves the directory's atime alone.
        names = tmp_listdir(config.ENV)
    except OSError:
        return
    seen = set()
    for name in names:
        if name.endswith(".env"):
            with suppress(config.Error, OSError, ValueError):
                yield from _configured_tmp_entries(now, config.ENV / name, seen)


def home_folders(*, automatic=False):
    """Each folder of ak's home that keeps nothing forever, and how long an entry stays there
    unchanged: a task file, and a file fetched from the Mac, as long as a run directory; in a
    manual pass, anything at the top not ak's own (`config.OWN`) a week, as the notes, backups
    and scripts seats once left there."""
    managed = ((config.HOME / "tasks", RUN_DIR_AGE),
               (macbridge.home() / "inbox", RUN_DIR_AGE))
    return managed if automatic else ((config.HOME, GC_AGE), *managed)


def home_entry_age(path, *, automatic=False):
    """How long `path` must stay untouched to go as a home-entry, or None if outside scope."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        return None
    for folder, age in reversed(home_folders(automatic=automatic)):
        if not folder.is_absolute() or ".." in folder.parts or not path.is_relative_to(folder):
            continue
        rel = path.relative_to(folder)
        if not rel.parts or (folder == config.HOME and rel.parts[0] in config.OWN):
            continue
        return age if retention.safe(folder) and folder.is_dir() and retention.safe(path) else None
    return None


def held_home_paths():
    """Open paths and task files still named by jobs: a queued task's is read when its turn comes."""
    paths = tmp_processes()[0]
    if paths is None:
        return None
    if retention.safe(config.JOBS):
        for directory in retention.children(config.JOBS):
            for task in (jobs.read_job_safely(directory) or {}).get("tasks") or ():
                if isinstance(task, dict) and isinstance(task.get("task_file"), str):
                    paths.add(task["task_file"])
    return paths


def stale_home_entries(now, *, automatic=False):
    """The largest parts of each home folder nothing changed for its age, whole.

    An entry with something newer inside is looked into, so a project's old task files go
    while its new ones stay.  What a process holds, and a task file a job still names, stay.
    """
    paths = held_home_paths()
    if paths is None:
        return
    for folder, age in home_folders(automatic=automatic):
        yield from home_entries(folder, age, now, paths)


def home_entries(folder, age, now, paths):
    if not retention.safe(folder) or not folder.is_dir():
        return
    try:
        names = tmp_listdir(folder)
    except OSError:
        return
    for name in names:
        path = folder / name
        if folder == config.HOME and name in config.OWN:
            continue
        why = untouched(path, now, paths, age)
        if why:
            yield {"action": "remove", "kind": "home-entry", "path": str(path), "age": age,
                   "why": why}
        elif retention.safe(path) and path.is_dir():
            yield from home_entries(path, age, now, paths)


def remove_home_entry(path, partial, *, automatic):
    """Record each deletion in case the folder stays, even on an error."""
    age = home_entry_age(path, automatic=automatic)
    if age is None:
        return False
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISREG(info.st_mode):
        identity = retention._stat_fingerprint(info)

        def eligible():
            current = home_entry_age(path, automatic=automatic)
            return (current is not None
                    and untouched(path, time.time(), held_home_paths(), current,
                                  expected=identity) is not None)

        return retention.remove_tmp_file(path, identity, check=eligible)
    entries = {}
    if not untouched(path, time.time(), held_home_paths(), age,
                     observe=entries.__setitem__):
        return False
    if not stat.S_ISDIR(entries[path].st_mode):
        return False

    # A writer can create a new file between the final scan and the first unlink, or open
    # the next task after any unlink. Confirm every scanned directory is still unchanged
    # before starting, then work backwards so only rmdir removes a directory.
    for entry, before in entries.items():
        if stat.S_ISDIR(before.st_mode):
            try:
                if retention.fingerprint(entry) != retention._stat_fingerprint(before):
                    return False
            except OSError:
                return False
    touched = set()
    for child, before in reversed(entries.items()):
        if retention.busy(path, held_home_paths()):
            return False
        with retention.reading(child.parent, directory=True) as parent:
            if (child.parent in entries and child.parent not in touched
                    and retention._stat_fingerprint(os.fstat(parent))
                    != retention._stat_fingerprint(entries[child.parent])):
                return False
            current = os.stat(child.name, dir_fd=parent, follow_symlinks=False)
            if not os.path.samestat(before, current):
                return False
            if stat.S_ISDIR(before.st_mode):
                try:
                    os.rmdir(child.name, dir_fd=parent)
                except OSError as exc:
                    if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                        return False
                    raise
            elif retention._stat_fingerprint(before) == retention._stat_fingerprint(current):
                os.unlink(child.name, dir_fd=parent)
            else:
                return False
            touched.add(child.parent)
            if child != path:
                partial.append(str(child))
    if retention.present(path):
        return False
    partial.clear()  # The whole folder goes in the report instead.
    return True


def stale_conversations(now):
    """Each conversation a harness keeps and never ends itself (`conversation_stores`) that
    nobody wrote to for a run directory's age and nobody holds open, and each one kept as rows
    of a harness's database that it names idle for as long (`idle_conversations`), by its id.
    Never one a seat holds (`conversation_free`): what its owner said there is what its done
    check reads."""
    # read only once a conversation would go: the seats are read as every reader reads them,
    # moving access times, where the rest of planning reads with O_NOATIME (`retention.reading`)
    seats = functools.cache(held_conversations)
    for item in idle_conversations(now - RUN_DIR_AGE):
        if conversation_free(item["harness"], item["id"], seats):
            yield {"action": "remove", "kind": "conversation", "path": item["id"], **item,
                   "why": f"untouched for {RUN_DIR_AGE // 86400} days"}
    paths = tmp_processes()[0]
    if paths is None:
        return
    for store in conversation_stores():
        for path in sorted(Path(store["root"]).glob(store["pattern"])):
            why = conversation_stale(path, now, paths, store["names"])
            named = why and store["id"].fullmatch(path.name)
            if named and conversation_free(store["harness"], named[1], seats):
                yield {"action": "remove", "kind": "conversation", "path": str(path),
                       "harness": store["harness"], "conversation": named[1],
                       "names": store["names"], "why": why}


def conversation_free(harness, conversation, seats=None):
    """Whether no seat holds that conversation of that harness, as `seats()` reads the seats,
    by default from their records as they are now (`held_conversations`)."""
    held, unknown = (seats or held_conversations)()
    return not (unknown & {None, harness} or conversation in held)


def held_conversations():
    """(The id of each conversation a seat's record holds, its current one and each it left, as
    `notify.conversations_of` gives them; each harness a seat of which cannot say which it holds,
    or {None} where gc cannot tell a seat's harness: its records unread, a harness no name, or its
    model gone and remembered nowhere, whose record alone is no harness's reading.)"""
    held, unknown = set(), set()
    with look.aside():      # the records as they are now, never a pass's earlier look at them
        try:
            seats = config.every_session_record()
        except config.Error:
            return held, {None}
        for name, seat in seats.items():
            left = seat.get("left", [])
            if not isinstance(left, list) or not all(isinstance(was, dict) for was in left):
                return held, {None}
            # those it left are its record's even where its current one cannot be read
            current = notify.conversation_of(name)
            for harness, conversation in (
                    *((was.get("harness"), was.get("conversation")) for was in left),
                    (current[0].name, current[3]) if current else (orch.seat_harness(seat), None)):
                if not isinstance(harness, str) or not harness:
                    return held, {None}
                if isinstance(conversation, str) and conversation:
                    held.add(conversation)
                else:
                    unknown.add(harness)
    return held, unknown


def conversation_stale(path, now, paths, names):
    if not retention.safe(path, names) or retention.busy(path, paths):
        return None
    at = last_write(path)
    if at is None or not retention.expired(at, now, RUN_DIR_AGE):
        return None
    return f"untouched for {int((now - at) // 86400)} days"


def conversation_ends(item, *parts):
    """Whether that conversation may go now: still stale, held by no seat, and each part of it
    its harness keeps elsewhere (Muse's cached views) ours, reached through no link and held by
    nobody."""
    paths = tmp_processes()[0]
    return (conversation_stale(Path(item["path"]), time.time(), paths, item["names"]) is not None
            and conversation_free(item["harness"], item["conversation"])
            and all(retention.safe(part) and not retention.busy(part, paths) for part in parts))


def last_write(path):
    """When a conversation's file, or the newest file in its folder, last changed; an empty
    folder's own time, None for anything else, or for what cannot all be read, which stays.
    Only files count: a harness rescanning its sessions changes their folders' times, and a
    deleted lock file is no write.  Links are not followed."""
    unread = []
    try:
        if path.is_file():
            return path.lstat().st_mtime
        if not path.is_dir():
            return None
        times = [os.lstat(os.path.join(root, name)).st_mtime
                 for root, _, files in os.walk(path, onerror=unread.append) for name in files]
        at = max(times, default=path.lstat().st_mtime)
    except OSError:
        return None
    return None if unread else at


def leftovers():
    """{path: when reported} of checkouts gc could not take whole and will not try again."""
    return retention.read_json(config.STATE / "gc-leftovers.json") or {}


REMOTE_BRANCH_IF = "if its pull request is closed unmerged and origin still holds it as pushed"


def pushed_branch(state):
    """(repo, branch, delivery_sha, pr_url) for a run's own unmerged PR branch pushed to origin,
    or None."""
    if (not isinstance(state, dict) or state.get("merged") or state.get("review_pr")
            or state.get("foreign")):
        return None
    repo, branch = state.get("repo"), state.get("branch")
    sha, url = state.get("delivery_sha"), state.get("pr")
    if (not isinstance(repo, str) or not repo
            or not isinstance(branch, str) or not branch
            or branch.startswith(("-", "refs/")) or ":" in branch
            or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or not isinstance(url, str) or deliver.pr_parts(url) is None):
        return None
    return repo, branch, sha, url


def drop_remote_branch(state, report):
    """Remove `state`'s pushed branch from `origin` when its own PR is closed unmerged and the
    lease on `delivery_sha` still holds; report when GitHub does not answer or the push fails."""
    pushed = pushed_branch(state)
    if pushed is None:
        return
    repo, branch, sha, url = pushed

    def keep(why):
        report(f"gc: kept remote-branch {branch}: {' '.join(str(why).split())}")

    try:
        data, why = deliver.gh_json(config.RUNS if config.RUNS.is_dir() else None,
                                    "pr", "view", url, "--json", "state", once=True)
    except (gitcall.Stopped, config.Error, OSError, subprocess.SubprocessError) as exc:
        data, why = None, exc
    pr_state = data.get("state") if isinstance(data, dict) else None
    if pr_state not in ("OPEN", "MERGED", "CLOSED"):
        return keep(why or f"{url} did not answer")
    if pr_state != "CLOSED":
        return
    if not retention.safe(Path(repo)) or orch.git_dirs(Path(repo)) is None:
        return keep(f"{repo} is not a safe git repository")
    ref = f"refs/heads/{branch}"
    try:
        env = gitcall.project_env(repo)
        # Let pre-push hooks change checkouts without letting the push find a parent repo.
        parent = str(Path(repo).parent)
        if os.pathsep not in parent:
            env.update(GIT_DIR=None, GIT_CEILING_DIRECTORIES=parent)
        code, out = gitcall.git_out(repo, "push", f"--force-with-lease={ref}:{sha}",
                                    "origin", "--delete", ref, env=env)
    except (gitcall.Stopped, config.Error, OSError, subprocess.SubprocessError) as exc:
        code, out = 1, exc
    if code != 0:
        return keep(out or "git push refused")
    report(f"gc: remove remote-branch {branch}")


def _kept_worktree_reason(wt, state, now):
    """Explain a recent checkout from the record seen at its own path."""
    if (not state or state.get("run_id") != wt.name or state.get("worktree") != str(wt)
            or state.get("repo") == str(wt) or state.get("scratch", False) is not False
            or not worktrees.provably_final(state)):
        return None
    finished = state.get("finished_at")
    age = ""
    if record.finite_number(finished) and 0 < finished <= now:
        if retention.expired(finished, now, GC_AGE):
            return None
        age = f" {terminal.format_age(now - finished)} ago"

    end = state["state"]
    if end == "stopped":
        why = "kept when the run stopped" if state.get("stop_kept") is True else "run stopped"
        why += age
    elif end in record.FAILED:
        outcome = {"fail": "failed", "error": "ended in error", "blocked": "blocked"}
        why = f"run {outcome[end]}{age}"
    elif end == "pass" and state.get("merged", False) is False:
        why = f"passed{age}, no merge recorded"
    else:
        return None
    if state.get("checkout_kept") is True:
        why += ", could not save work"
    return why


def stale_worktree(wt, now, paths, left, *, automatic=False, kept=None):
    """The collector's item for a checkout under ~/.agentkit/wt nothing comes back for, or None.

    One whose run left no record, a day after its last use (`last_used`): the line's
    scratch, a seat's own checkout, or one whose run never wrote its `run.json` -- unless one
    is being written, somebody is in the run's directory, or it holds work not yet committed
    (`holds_work`, or under automatic collection any entry in a folder without `.git`).  A record that
    cannot be read is still a record.
    And a run that passed and whose delivery
    ended without a merge -- the merge failed, or none was asked for -- a week after it
    ended: its branch keeps the commits, and `from:` relaunches from it.  A pass whose
    delivery never got that far keeps its tree for the `ak run resume` that finishes it.
    Never one gc already reported as left behind, one somebody is in, or one `clearable`
    refuses.
    """
    if (str(wt) in left or wt.parent != config.WT or not clearable(wt)
            or retention.busy(wt, paths)):
        return None
    directory = config.RUNS / wt.name
    if record.writing(directory) or retention.busy(directory, paths):
        return None
    if _present_state(directory / "run.json") is False:
        empty = orphan_empty(wt) if automatic else False
        if empty is None:
            reason = "unrecognized"
        elif not retention.expired(wt.lstat().st_mtime if empty else last_used(wt),
                                   now, retention.EPHEMERAL_AGE):
            reason = "recent"
        elif not empty and holds_work(wt, orch.git_dirs(wt), automatic=automatic):
            reason = "may hold work"
        else:
            return {"action": "remove", "kind": "orphan-worktree", "path": str(wt),
                    "why": "no run record", **({"empty": True} if empty else {})}
        if kept is not None:
            kept[str(directory)] = wt, reason, False
        return None
    state = retention.read_json(directory / "run.json")
    if _unmerged_pass_due(directory, state, now):
        finished = state["finished_at"]
        pushed = pushed_branch(state)
        return {"action": "remove", "kind": "unmerged-worktree", "path": str(wt),
                "why": f"passed, never merged, ended {int((now - finished) // 86400)} days ago",
                **({"retry_save": True} if kept_checkout(state) else {}),
                **({"remote_branch": pushed[1]} if pushed else {})}
    if kept is not None and (why := _kept_worktree_reason(wt, state, now)):
        kept[str(directory)] = wt, why, True
    return None


def last_used(wt):
    """When a checkout was last used: its folder changed, git wrote its index (an add, a
    commit, a checkout, a reset) or moved its HEAD (an empty commit, an amend, a soft reset),
    whichever is newest.

    HEAD's move is the time its reflog's newest entry holds, not that log's file time: the
    repository's own housekeeping (`git gc`, `git reflog expire --all`) rewrites every
    checkout's log at once, keeping its entries, and 75 checkouts a day unused waited another
    day for it.
    """
    times = [wt.lstat().st_mtime]
    code, out = orch.git_in(wt, "rev-parse", "--path-format=absolute", "--git-path", "index")
    if code == 0:
        try:
            times.append(os.lstat(out.removesuffix(b"\n")).st_mtime)
        except OSError:
            pass
    code, out = orch.git_in(wt, "log", "-g", "-1", "--date=unix", "--format=%gd")
    if code == 0:
        try:
            times.append(int(out.rstrip(b"}\n").rpartition(b"{")[2]))
        except ValueError:
            pass
    return max(times)


def orphan_empty(wt):
    """Under automatic collection, inspect `wt` before invoking Git so plain folders never
    have links followed or files read: True when `.git` is absent and the folder is empty,
    False when `.git` exists (Git worktree checks decide), None when `.git` is absent and the
    folder holds anything or cannot be inspected."""
    try:
        with retention.reading(wt, directory=True) as fd:
            try:
                os.lstat(".git", dir_fd=fd)
                return False
            except FileNotFoundError:
                with os.scandir(fd) as entries:
                    return True if next(entries, None) is None else None
    except OSError:
        return None


def holds_work(wt, dirs, *, automatic):
    """Whether removing a Git checkout no run owns could lose work not yet committed, as git
    sees it.

    A checkout ak never finished making, still locked as `gitcall.MAKING`, holds none.
    The line's scratch -- detached, its own git directory holding the lander's mark
    (`land.SCRATCH_MARK`) -- is a killed lander's: its output is nobody's.  A seat builds on
    a branch in a worktree, whose branches and commits stay in its repository when the
    checkout goes: it holds no work while `git status` lists nothing, staged or not,
    untracked files included. Without a run record, automatic collection cannot tell
    ignored build output from a private draft. Only manual collection treats it as output.
    Anything else holds work, or may:
    a clone, a repository inside it (`inner_repository`), a checkout locked, one detached,
    and one git cannot read.  What else `git status` does not show, gc does not see.
    """
    if dirs is None:
        # Only manual collection takes remnants whose .git is already gone.
        return automatic or _git_present(wt) is not False
    known, private = orch.git_in(wt, "rev-parse", "--absolute-git-dir")
    if not dirs[1] or known != 0:
        return True
    private = Path(os.fsdecode(private.removesuffix(b"\n")))
    lock = None
    if _present_state(private / "locked") is not False:
        try:
            lock = retention.read_bytes(private / "locked").rstrip(b"\n")
        except OSError:
            return True
    if lock == gitcall.MAKING.encode():
        return False
    code, _ = orch.git_in(wt, "symbolic-ref", "-q", "HEAD")
    if code == 1:
        return not (private / land.SCRATCH_MARK).is_file()
    if code != 0 or lock is not None or inner_repository(wt, private):
        return True
    # The checkout itself, read without taking git's index lock or running its file monitor
    code, out = orch.git_in(wt, f"--work-tree={wt}", "--no-optional-locks", "-c",
                            "core.fsmonitor=false", "status", "--porcelain",
                            "--untracked-files=all", "--ignore-submodules=none",
                            "--ignored=matching" if automatic else "--ignored=no")
    return code != 0 or out != b""


def inner_repository(wt, private):
    """Why the checkout at `wt`, its git directory `private`, holds more of another repository
    than git lists for the checkout itself, or "": a submodule's commits stay in `modules/` and
    its folder's files are its own, and a `.git` beside tracked files is never named."""
    submodule = "a submodule has commits or files here"
    if os.path.lexists(private / "modules"):
        return submodule
    code, staged = orch.git_in(wt, "ls-files", "-s", "-z")
    if code != 0:
        return "git could not list its files"
    folders = set()
    for entry in staged.split(b"\0")[:-1]:
        path = os.fsdecode(entry.partition(b"\t")[2])
        if not entry.startswith(b"160000 "):
            folders.add(os.path.dirname(path))
        elif any(Path(wt, path).glob("*")):
            return submodule
    for folder in sorted({up for each in folders for up in (Path(each), *Path(each).parents)}):
        if folder != Path() and os.path.lexists(Path(wt, folder, ".git")):
            return f"{gitcall.shown(str(folder))}/ is a repository of its own"
    return ""


def scratches(directory, *, directories=False):
    """Each scratch folder in a run's folder, and whether its maker lives.  Its
    mark alone decides: a box's processes see the folder under another path, so no look at
    who holds it proves anything."""
    for folder in retention.children(directory, directories=directories):
        if report := activity.REPORT.fullmatch(folder.name):
            if retention.safe(folder) and folder.is_dir():
                yield folder, activity.writer_alive(report)
            continue
        maker = retention.read_json(folder / record.SCRATCH)
        if maker is not None:
            yield folder, retention.writer_active(maker)


def scratch_lives(directory):
    """Whether a run's folder holds a scratch whose maker lives: the folder stays whole."""
    return any(living for _, living in scratches(directory))


def left_scratch():
    """Each scratch folder in a run's folder whose maker is gone, the run in any
    state: a killed one removes none of its own, and a run's folder stays 30 days (645 in 226
    runs, 27 GiB, 12 Nov 2026)."""
    for directory in retention.children(config.RUNS, directories=True):
        for folder, living in scratches(directory, directories=True):
            if not living:
                yield {"action": "remove", "kind": "run-scratch", "path": str(folder)}


def clear_scratch(folder):
    """Remove `folder`, one `left_scratch` named, its mark last, and back if `folder` itself
    cannot go: one a removal cannot finish keeps it, and the next collection tries again.
    Each folder is opened through the one holding it, never through a link, and opened to its
    owner, as `TemporaryDirectory`'s own removal opens what its command closed: a name a link
    took meanwhile fails the removal.
    Only the folder it is in stays open, so no depth meets a limit on open files or recursion:
    it climbs back through `..`, and one moved meanwhile, whose `..` is no longer the folder
    it came down from, fails the removal rather than lose that folder's names elsewhere."""
    with retention.reading(folder.parent, directory=True) as parent:
        if activity.REPORT.fullmatch(folder.name):
            return activity.clear_report(folder.name, parent=parent)
        fd = _opened(folder.name, parent)
        try:
            names, above = [name for name in os.listdir(fd) if name != record.SCRATCH], []
            while names or above:
                if names:
                    name = names.pop()
                    try:
                        os.unlink(name, dir_fd=fd)
                    except IsADirectoryError:
                        above.append((name, names, os.fstat(fd)))
                        fd, outer = _opened(name, fd), fd
                        os.close(outer)
                        names = os.listdir(fd)
                    continue
                name, names, came_from = above.pop()
                fd, inner = os.open("..", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd), fd
                os.close(inner)
                if not os.path.samestat(os.fstat(fd), came_from):
                    raise OSError(f"{name} moved while it was removed")
                os.rmdir(name, dir_fd=fd)
            with os.fdopen(os.open(record.SCRATCH, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd),
                           "rb") as mark:
                maker = mark.read()
            os.unlink(record.SCRATCH, dir_fd=fd)
            try:
                os.rmdir(folder.name, dir_fd=parent)
            except OSError:
                with os.fdopen(os.open(record.SCRATCH, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                       0o600, dir_fd=fd), "wb") as mark:
                    mark.write(maker)
                raise
        finally:
            os.close(fd)


def _opened(name, parent):
    with record.writable_scratch(name, parent) as held:
        return os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=held)


def stale_worktrees(now, paths, *, automatic=False, kept=None):
    if not retention.safe(config.WT):
        return []
    left = _read_leftovers()
    if left is None:
        return []
    return [item for wt in retention.children(config.WT)
            if (item := stale_worktree(wt, now, paths, left, automatic=automatic, kept=kept))]


def _tree_busy(tree):
    return retention.busy(tree, retention.process_paths())


def _target_registration(tree, dirs, observed, held):
    """Pin and snapshot the checkout's Git directory before the final eligibility checks."""
    if dirs is None or not dirs[1]:
        return None
    try:
        dot = tree / ".git"
        admin = retention.git_directory(tree, follow_links=True)
        if (admin.parent != dirs[0] / "worktrees" or observed[dot].st_uid != os.getuid()
                or any(retention.fingerprint(p) != retention._stat_fingerprint(observed[p])
                       for p in (tree, dot))):
            return None
        return _pin_registration(admin, held)
    except (OSError, ValueError):
        return None


def _pin_registration(admin, held):
    parent_fd = held.enter_context(retention.reading(admin.parent, directory=True))
    admin_fd = held.enter_context(retention.reading(admin, directory=True))
    entries = _observe_admin(admin, admin_fd)
    if entries is None:
        raise ValueError(f"busy or uncertain Git directory {admin}")
    indexes = {p: _index_digest(p) for p in entries
               if p.parent == admin and (p.name == "index" or p.name.startswith("sharedindex."))}
    return admin, parent_fd, entries, indexes


def _index_digest(path):
    with retention.reading(path) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _observe_admin(admin, admin_fd):
    """Snapshot every admin entry, returning None if unsafe or changed."""
    fp, flags = retention._stat_fingerprint, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        root_info = os.fstat(admin_fd)
        if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != os.getuid():
            return None
        observed, dirs, stack = {admin: root_info}, [(admin, root_info)], [(admin, admin_fd, False)]
        try:
            while stack:
                folder, fd, owned = stack.pop()
                try:
                    if fp(os.fstat(fd)) != fp(observed[folder]):
                        return None
                    for name in os.listdir(fd):
                        child, info = folder / name, os.lstat(name, dir_fd=fd)
                        if info.st_uid != os.getuid() or name.endswith(".lock"):
                            return None
                        if stat.S_ISDIR(info.st_mode):
                            child_fd = os.open(name, flags, dir_fd=fd)
                            stack.append((child, child_fd, True))
                            child_info = os.fstat(child_fd)
                            if not os.path.samestat(info, child_info):
                                return None
                            observed[child] = child_info
                            dirs.append((child, child_info))
                        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                            observed[child] = info
                        else:
                            return None
                finally:
                    if owned:
                        os.close(fd)
        finally:
            for _, fd, owned in stack:
                if owned:
                    os.close(fd)
        # Unlink lock and back-pointers first so a concurrent lock or move aborts before HEAD/index.
        for name in ("commondir", "gitdir", "locked"):
            if (entry := admin / name) in observed:
                observed[entry] = observed.pop(entry)
        if any(fp(directory.lstat()) != fp(before) for directory, before in dirs):
            return None
        return observed
    except OSError:
        return None


def _points_to(admin, tree, raw=None):
    # Resolve the back-pointer's parent on both sides of checkout removal.
    back = (retention.read_bytes(admin / "gitdir") if raw is None else raw).rstrip(b"\r\n")
    if not back.endswith(b"/.git") or b"\0" in back:
        raise ValueError(f"invalid backlink in {admin}")
    checkout = (admin / os.fsdecode(back)).parent
    return (checkout.name == tree.name
            and retention.resolved_directory(checkout.parent) == tree.parent)


def _unchanged_registration(tree, target, *, after_status=False):
    admin, parent_fd, entries, indexes = target
    fp = retention._stat_fingerprint
    lock = admin / "locked"
    try:
        if (not retention.safe(admin) or not os.path.samestat(admin.parent.lstat(), os.fstat(parent_fd))
                or retention.shared_directory(admin) != admin.parent.parent
                or (after_status and retention.git_directory(tree, follow_links=True) != admin)):
            return False
        if not _points_to(admin, tree):
            return False
        if (_present_state(lock) != (lock in entries)
                or (lock in entries and retention.read_bytes(lock).rstrip(b"\n") != gitcall.MAKING.encode())):
            return False
        for path, before in entries.items():
            current = path.lstat()
            if fp(current) != fp(before):
                # Git freshens split-index timestamps even with --no-optional-locks.
                if (not after_status or path not in indexes or path.name == "index"
                        or fp(current)[:-2] != fp(before)[:-2]):
                    return False
                entries[path] = current
            # A same-size edit within one filesystem clock tick leaves the fingerprint unchanged.
            if path in indexes and _index_digest(path) != indexes[path]:
                return False
        return True
    except (OSError, ValueError):
        return False


def _retire_worktree_registration(tree, target, verify=None):
    admin, _, entries, _ = target
    held = set()
    paths = retention.process_paths(own_locks=(admin,), held=held)
    if retention.busy(admin, paths) or retention.busy(tree, held):
        return False
    if verify:
        verify(expected=admin)
    return (_unchanged_registration(tree, target) and _present_state(tree) is False
            and _remove_observed(admin, entries))


def _unfinished_detached_sibling(admin, tree, raw_head):
    # An interrupted `git worktree add` can leave a detached entry with a zero-byte
    # gitdir and no index; only a different admin directory with no operation state
    # can be unrelated here, since Git skips empty-gitdir entries on branch deletion.
    target = tree.name
    if (not target or not retention.safe(admin)
            or re.fullmatch(rf"{re.escape(target)}[0-9]*", admin.name) is not None
            or re.fullmatch(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?\r?\n?", raw_head) is None):
        return False
    allowed_files = {"HEAD", "gitdir", "commondir", "locked", "index.lock"}
    with retention.reading(admin, directory=True) as fd:
        names = set(os.listdir(fd))
    if not names <= (allowed_files | {"logs", "refs"}):
        return False
    files = [admin / name for name in names & (allowed_files - {"HEAD", "gitdir"})]
    if "refs" in names:
        with retention.reading(admin / "refs", directory=True) as fd:
            if os.listdir(fd):
                return False
    if "logs" in names:
        with retention.reading(admin / "logs", directory=True) as fd:
            log_names = set(os.listdir(fd))
        if not log_names <= {"HEAD"}:
            return False
        if "HEAD" in log_names:
            files.append(admin / "logs" / "HEAD")
    return all(retention.safe(path) and stat.S_ISREG(path.lstat().st_mode) for path in files)


def _run_registration(common, tree, ref, env):
    def holds_branch(admin):
        if not retention.safe(admin / "HEAD"):
            raise ValueError(f"unsafe HEAD in {admin}")
        # Resolve symbolic chains in the shared repository even if the checkout is gone.
        pinned = {**env, "GIT_DIR": str(admin), "GIT_COMMON_DIR": str(common)}
        return gitcall.head_branch(common, env=pinned) == ref

    # Git's listing skips unreadable entries. A second backlink, or a branch
    # registered at another path, makes the missing checkout ambiguous.
    if holds_branch(common):
        raise ValueError(f"conflicting registration in {common}")
    folder = common / "worktrees"
    if _present_state(folder) is False:
        return None, {}
    found, skipped = None, {}
    with retention.reading(folder, directory=True) as fd:
        for name in os.listdir(fd):
            admin = folder / name
            raw_gitdir = retention.read_bytes(admin / "gitdir")
            if raw_gitdir == b"":
                raw_head = retention.read_bytes(admin / "HEAD")
                if _unfinished_detached_sibling(admin, tree, raw_head):
                    skipped[admin] = (retention.fingerprint(admin),
                                      retention.fingerprint(admin / "gitdir"),
                                      retention.fingerprint(admin / "HEAD"))
                    continue
                raise ValueError(f"invalid backlink in {admin}")
            matches = _points_to(admin, tree, raw_gitdir)
            if matches != holds_branch(admin) or (matches and found is not None):
                raise ValueError(f"conflicting registration in {admin}")
            if matches:
                found = admin
    return found, skipped


def retire_missing_checkout(repo, tree, branch):
    """Retire only a clean private index. Return the check to repeat before branch deletion."""
    if not isinstance(branch, str) or not branch.startswith("ak/"):
        raise ValueError("unknown run branch")
    registration = gitcall._registration(repo)
    (_, _, common, *_), _, _ = registration
    if not retention.safe(Path(repo) / ".git"):
        raise ValueError(f"unsafe repository at {repo}")
    ref = f"refs/heads/{branch}"
    tip = retention.git_ref(common, ref)
    project = gitcall.project_env(repo)
    admin, skipped = _run_registration(common, tree, ref, project)

    def verify(*, expected=None, commit=tip):
        if (commit != tip or gitcall._registration(repo) != registration
                or _run_registration(common, tree, ref, project) != (expected, skipped)
                or retention.git_ref(common, ref) != tip or _present_state(tree) is not False):
            raise ValueError("repository, branch or checkout changed")

    if admin is not None:
        with ExitStack() as held:
            target = _pin_registration(admin, held)
            _, _, entries, _ = target
            # A clean parent index says nothing about a private submodule in modules/.
            known = {".", "HEAD", "ORIG_HEAD", "index", "commondir", "gitdir", "logs", "logs/HEAD",
                     "refs", "COMMIT_EDITMSG", "FETCH_HEAD"}
            if (not tip or admin / "index" not in entries
                    or any(str(p.relative_to(admin)) not in known for p in entries)
                    or not _unchanged_registration(tree, target)):
                raise ValueError(f"unverified Git directory {admin}")
            env = {**project, "GIT_INDEX_FILE": str(admin / "index"),
                   "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"}
            if (gitcall.common_dir(repo, env) != common
                    or gitcall.git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}", env=env) != tip
                    or gitcall.git_out(repo, "diff-index", "--cached", "--quiet",
                                       "--ignore-submodules=none", tip, "--", env=env)[0]
                    or not _retire_worktree_registration(tree, target, verify)):
                raise ValueError(f"could not confirm and retire a clean index in {admin}")
    verify()
    return verify


def clear_tree(tree, report, *, only_if=None, run_dir=None, observed=None):
    """Remove an observed orphan and only its own unchanged registration.
    A repository-wide prune can lose an inaccessible sibling's index."""
    dirs = orch.git_dirs(tree)
    with ExitStack() as held:
        target = _target_registration(tree, dirs, observed, held) if observed is not None else None
        if _tree_busy(tree) or (only_if and not only_if(dirs)):
            worktrees.refuse(tree, run_dir)
            return False
        if observed is not None:
            if target and not _unchanged_registration(tree, target, after_status=True):
                target = None
            # Even a failed traversal can have taken .git. Judge what remains below.
            with suppress(OSError):
                if _remove_observed(tree, observed, best_effort=True) and target:
                    _retire_worktree_registration(tree, target)
            return True

    retention.remove(tree, directory=True, ignore_errors=True)
    if dirs is not None and dirs[1] and dirs[0].is_dir():
        # named, not found by looking: git's safe.bareRepository refuses one it only finds
        named = f"--git-dir={dirs[0]}"
        try:
            run.git(dirs[0], named, "worktree", "unlock", str(tree), check=False)
            run.git(dirs[0], named, "worktree", "prune", check=False)
        except run.Stopped as exc:
            report(f"gc: {tree}: {exc}")
    return True


def unremovable(tree):
    """Whether a tree holds a directory this user cannot empty: another user's, or one shut
    to writing.  No retry changes either."""
    def shut(path):
        return not os.path.islink(path) and not os.access(path, os.R_OK | os.W_OK | os.X_OK)
    if shut(tree):
        return True
    return any(shut(os.path.join(root, name)) for root, dirs, _ in os.walk(tree) for name in dirs)


def clearable(tree):
    """Whether gc may empty that tree by hand: straight under ~/.agentkit/wt, work or tmp,
    this user's, reached through no link, and nowhere under ~/code."""
    return (tree.parent in (config.WT, config.WORK, config.TMP) and retention.safe(tree)
            and tree.is_dir() and not worktrees.under_code(tree))


def _present_state(path):
    """True if `path` exists, False if confirmed absent, None if lstat stays inconclusive."""
    for attempt in range(2):
        try:
            os.lstat(path)
            return True
        except FileNotFoundError:
            # A single miss could discard the entire ledger or retire a live entry.
            if attempt:
                return False
        except PermissionError:
            return None
        except (OSError, ValueError):
            if attempt:
                return None
    return None


def _read_leftovers():
    """Existing leftovers dict for updating, {} if absent, or None if unreadable."""
    ledger = config.STATE / "gc-leftovers.json"
    for attempt in range(2):
        if _present_state(ledger) is False:
            return {}
        try:
            data = json.loads(retention.read_bytes(ledger))
            return data if isinstance(data, dict) else None
        except (ValueError, RecursionError):
            return None
        except OSError:
            if attempt:
                return None
    return None


def _write_leftovers(current, add=None):
    ledger = config.STATE / "gc-leftovers.json"
    for _ in range(2):
        if retention.safe(config.STATE) and all(
                _present_state(p) is False or retention.safe(p)
                for p in (ledger, ledger.with_suffix(".tmp"))):
            break
    else:
        return False
    left = current if add is None else {**current, str(add): time.time()}
    config._write_json(ledger, left)
    return True


def _prune_leftovers():
    # A full disk can outlast the removal. Retry retirement under the same
    # collector lock even on a later pass with no checkouts to remove.
    current = _read_leftovers()
    if current:
        left = {path: at for path, at in current.items() if _present_state(Path(path)) is not False}
        if left != current:
            _write_leftovers(left)


def _git_present(tree):
    """True if `tree/.git` exists, False if confirmed absent, None if lookup stays inconclusive."""
    state = _present_state(tree / ".git")
    if state is None:
        try:
            with retention.reading(tree, directory=True) as fd:
                return ".git" in os.listdir(fd)
        except OSError:
            return None
    return state


def _report_leftover(tree, report):
    report(f"gc: left {tree}: this user could not remove everything. "
           "Check the remaining files. gc will not try again.")


def _observe_checkout(tree, *, best_effort=False):
    # _remove_observed takes siblings in reverse order. Leave .git until last
    # so a changed file can stop removal while the checkout is still registered.
    dot = tree / ".git"
    observed = {tree: tree.lstat(), dot: None}
    pending = [tree]
    while pending:
        folder = pending.pop()
        try:
            with retention.reading(folder, directory=True) as fd, os.scandir(fd) as entries:
                before = retention._stat_fingerprint(observed[folder])
                if retention._stat_fingerprint(os.fstat(fd)) != before:
                    return None
                children = {folder / entry.name: entry.stat(follow_symlinks=False) for entry in entries}
        except PermissionError:
            if not best_effort or folder == tree:
                return None
            # An inaccessible build directory stays. Its siblings can still go.
            del observed[folder]
            continue
        for child, info in children.items():
            if stat.S_ISDIR(info.st_mode):
                if info.st_uid != os.getuid():
                    if not best_effort:
                        return None
                    continue
                pending.append(child)
            observed[child] = info
    return observed if observed.get(dot) is not None else None


def remove_orphan(tree, report, known, *, automatic, run_dir):
    had_git = _git_present(tree)
    observed = None
    if had_git:
        # A save during the listing must face the final Git and process checks.
        # After those checks only the entries we saw are candidates for unlink.
        with suppress(OSError):
            observed = _observe_checkout(tree, best_effort=True)
        if observed is None:
            worktrees.refuse(tree, run_dir)
            return False

    def ready(dirs):
        if had_git != (dirs is not None) or holds_work(tree, dirs, automatic=automatic):
            return False
        if not had_git:
            return True
        # Check for writers on both sides of Git status. Only then reserve
        # protection, just before removal can turn the checkout into a plain folder.
        if _tree_busy(tree):
            return False
        try:
            return _write_leftovers(known, tree)
        except OSError as exc:
            report(f"gc: kept {tree}: {exc}")
            return False

    if not clear_tree(tree, report, only_if=ready, run_dir=run_dir, observed=observed):
        return False
    if not had_git:
        return left_behind(tree, report, run_dir=run_dir, cleared=True, known=known) is False

    if _present_state(tree) is False:
        return True
    if not clearable(tree):
        worktrees.refuse(tree, run_dir)
        return False
    stuck = unremovable(tree)
    lost_git = _git_present(tree) is False
    busy = _tree_busy(tree)
    # An intact checkout can retry once idle. Check again in case .git
    # vanished during the activity scan, even if a writer vetoed removal.
    if lost_git or (stuck and not busy) or _git_present(tree) is not True:
        if busy:
            worktrees.refuse(tree, run_dir)
        _report_leftover(tree, report)
    else:
        worktrees.refuse(tree, run_dir)
        _write_leftovers(known)
    return False


def left_behind(tree, report, *, run_dir=None, cleared=False, known=None):
    """Whether a tree gc just tried to remove is still there, or None on refusal.

    One that holds what this user cannot remove -- root's, from a container build inside
    a checkout -- gives up what is ours, is written down in gc-leftovers.json and is
    reported once; every planner passes it by from then on, since no daily retry changes
    it.  One still there for any other reason, or one `clearable` refuses, is left as it is.
    """
    if _present_state(tree) is False:
        return False
    if not clearable(tree):
        return True
    stuck = unremovable(tree)
    if cleared and _tree_busy(tree):
        worktrees.refuse(tree, run_dir)
        return None
    if not stuck:
        return True
    if not cleared and not clear_tree(tree, report, run_dir=run_dir):
        return None
    if _present_state(tree) is False:
        return False
    current = _read_leftovers()
    if current is None:
        current = known
    if current is None or (str(tree) not in current and not _write_leftovers(current, tree)):
        worktrees.refuse(tree, run_dir)
        return None
    if str(tree) not in current:
        _report_leftover(tree, report)
    return True


def own_tree(state):
    """A run's own checkout or scratch workspace, `~/.agentkit/wt/<id>` or
    `~/.agentkit/work/<id>`: the one tree of a run gc removes.  None for anything else."""
    run_id, value = state.get("run_id"), state.get("worktree")
    if not isinstance(run_id, str) or not run_id or not isinstance(value, str) or not value:
        return None
    tree = Path(value)
    return tree if tree in (config.WT / run_id, config.WORK / run_id) else None


def kept_checkout(state, *, include_stop=False):
    if worktrees.merged_delivery(state) or state.get("scratch") is True:
        return False
    if state.get("checkout_kept"):
        return True
    # A stop can keep a branch before any save was tried. It also says kept
    # when the run never got its own checkout.
    if include_stop and state.get("state") == "stopped" and state.get("stop_kept"):
        tree, repo = own_tree(state), record.text(state, "repo")
        return (tree is not None and tree.parent == config.WT
                and repo is not None and Path(repo) != tree)
    return False


def uncertain_checkout(state):
    # Even a retry can discard the branch if a malformed merge flag reads as true.
    return kept_checkout(state, include_stop=True) and any(
        not isinstance(state.get(flag, False), bool) for flag in ("merged", "scratch"))


def old_run_scope(directory, state, paths, held, *, retry_kept=False):
    """What can expire with a run whose seat is gone."""
    try:
        if session_lives(transitions.launched_session(state)):
            return None
    except config.Error:
        return None
    tree = own_tree(state)
    kept = kept_checkout(state, include_stop=True)
    if kept:
        # Leave the checkout to the normal save path. Even after a successful
        # save the branch may hold the only copy, so only the record can expire.
        if tree != config.WT / directory.name or not retention.safe(config.WT):
            return None
        if retry_kept and not retention.busy(tree, paths) and clearable(tree):
            return "whole"
    elif tree is None or not retention.busy(tree, paths):
        return "whole"
    # A rename after the inventory cannot turn an open file into a stale argument.
    if worktrees.tree_missing(tree) and not retention.busy(tree, held):
        return "record" if kept else "missing"
    return None


def old_run_tree(state, left):
    """The checkout under ~/.agentkit/wt an old-run removal takes with its record, or None."""
    tree = own_tree(state)
    if (tree is not None and tree.parent == config.WT and not state.get("scratch")
            and str(tree) not in left and clearable(tree)
            and worktrees.checkout_removable(state)):
        return tree
    return None


def old_run_scratch(state, left):
    """The scratch workspace under ~/.agentkit/work an old-run removal takes with its record.

    Returns (path, None) when confirmed removable, (path, reason) when collection may still
    remove it but the target cannot be verified, or (None, None) when nothing there goes.
    """
    if not state.get("scratch") or not worktrees.tree_released(state, with_run=True):
        return None, None
    tree = own_tree(state)
    if tree is None or tree.parent != config.WORK:
        return None, None
    if left is not None and str(tree) in left:
        return None, None
    if (not retention.safe(config.WORK) or not config.WORK.is_dir()
            or worktrees.under_code(config.WORK)):
        return None, None
    present = _present_state(tree)
    if present is False:
        return None, None
    if present is None:
        return tree, "scratch output could not be inspected"
    if not clearable(tree):
        return None, None
    if left is None:
        return tree, "leftovers ledger unreadable"
    if state.get("scratch") is not True:
        return tree, "run record scratch flag is not a boolean"
    return tree, None


def _expired_checkout_eligible(directory, state, *, tip=None):
    """Age does not release what settlement keeps: a merged checkout that holds work beyond its
    delivery, or a not_needed one that holds a file its branch would not get."""
    merged = worktrees.merged_delivery(state)
    if not merged and (state.get("state") != "not_needed" or state.get("scratch")):
        return True
    repo, value = record.text(state, "repo"), record.text(state, "worktree")
    if not value or value == repo:
        return True
    wt = Path(value)
    if _present_state(wt) is False:
        return True
    try:
        if not merged:
            return worktrees.unsaved_entry(state, wt) is None
        branch = record.text(state, "branch")
        if not repo or not branch or wt != config.WT / directory.name:
            return False
        if commit := collectible_worktree(directory, state, allow_missing=False):
            # A different branch can also point at the delivered commit.
            head = retention.read_bytes(retention.git_directory(wt) / "HEAD")
            return ((tip is None or tip == commit)
                    and head.rstrip(b"\r\n") == os.fsencode(f"ref: refs/heads/{branch}"))
        # Only a genuinely stale pointer may go on to the separate delivery
        # proof in worktrees._unregistered. Git can rename registrations.
        admins = retention.common_directory(Path(repo)) / "worktrees"
        target = admins / wt.name
        if (_present_state(target) is not False
                or retention.read_bytes(wt / ".git") != b"gitdir: " + os.fsencode(target) + b"\n"):
            return False
        if _present_state(admins) is False:
            return True
        with retention.reading(admins, directory=True) as fd:
            return not any(_points_to(admins / name, wt) for name in os.listdir(fd))
    except (config.Error, OSError, ValueError):
        return False


def _run_locks(run_dir):
    """Lock files of `run_dir` this thread currently holds."""
    if run_dir is None:
        return ()
    directory = Path(run_dir)
    held = record.held_locks()
    return tuple(lock for key, lock in (
        (str(directory), directory / record.RECOVERY_LOCK),
        (f"{directory}/{record.DELIVERY_LOCK}", directory / record.DELIVERY_LOCK),
    ) if key in held)


def _run_dir_for(state, run_dir, wt):
    if run_dir is not None:
        return Path(run_dir)
    run_id = state.get("run_id")
    if isinstance(run_id, str) and run_id and Path(run_id).name == run_id and run_id != "..":
        return config.RUNS / run_id
    if wt.parent == config.WT and wt.name not in ("", ".."):
        directory = config.RUNS / wt.name
        if directory.is_dir() and not directory.is_symlink():
            return directory
    return None


def _checkout_idle(state, own_locks, run_dir=None):
    # Project cleanup can let a reader open run output while the checkout itself stays idle.
    # Only consult tree_missing when run activity would veto removal, so idle branch cleanup
    # never fails on a lookup of the removed checkout while busy output fails closed.
    wt = Path(state["worktree"])
    directory = _run_dir_for(state, run_dir, wt)
    paths = retention.process_paths(own_locks=(*own_locks, *_run_locks(directory)))
    if retention.busy(wt, paths):
        return False
    return directory is None or not retention.busy(directory, paths) or worktrees.tree_missing(wt)


def drop_tree(state, tree, report, keep_branch=None, with_run=False, run_dir=None, *,
              automatic=False):
    """`drop_checkout` for gc: True when gone, None on refusal.

    What a removal it was allowed to make could not take is `left_behind`'s to judge, and
    an error it met stands unless the tree is now recorded there.  A refusal -- a loop still
    going, a tree that is not the run's own, one reached through a link or under ~/code --
    is never followed by a removal by hand.
    """
    if uncertain_checkout(state):
        return None
    allowed = (tree is not None and own_tree(state) == tree and worktrees.tree_released(state, with_run)
               and clearable(tree)
               and (tree.parent == config.WORK and with_run if state.get("scratch")
                    else worktrees.checkout_removable(state)))
    owner = run_dir if run_dir is not None else (
        config.RUNS / state["run_id"] if allowed else None)
    known = _read_leftovers() if allowed else None

    # Even on error, retrying after stop_checkout releases the lock can erase a new draft.
    checkout = not state.get("scratch")
    try:
        if worktrees.drop_checkout(
                state, report, keep_branch=keep_branch, with_run=with_run, run_dir=run_dir,
                only_if=functools.partial(_checkout_idle, run_dir=run_dir), automatic=automatic) is None:
            return None
    except OSError:
        if not allowed:
            raise
        left = left_behind(tree, report, run_dir=owner, cleared=checkout, known=known)
        if left is None:
            return None
        if left and str(tree) not in leftovers():
            raise
        return not retention.present(tree)
    if not allowed or (kept_checkout(state) and keep_branch is not False):
        return tree is None or not retention.present(tree)
    left = left_behind(tree, report, run_dir=owner, cleared=checkout, known=known)
    return None if left is None else not left


def ended_worktree_due(directory, state, now):
    # A week permits another attempt to save the work, however old the run.
    return (retention.expired(state.get("finished_at"), now, GC_AGE)
            or (handback.already_handed_back(state)
                and not state.get("checkout_kept")
                and not worktrees.resume_holds_tree(state, directory)))


def _ended_worktree_eligible(directory, state, now, paths, left):
    return (state.get("state") in (*record.FAILED, "stopped")
            and worktrees.provably_final(state)
            and not retention.writer_active(state) and not retention.busy(directory, paths)
            and not record.writing(directory)
            and ended_worktree_due(directory, state, now)
            and worktrees.disposable_workspace(directory, state) and state["worktree"] not in left
            and not retention.busy(Path(state["worktree"]), paths))


def _unmerged_pass_due(directory, state, now):
    return (bool(state) and state.get("run_id") == directory.name
            and state.get("worktree") == str(config.WT / directory.name)
            and not uncertain_checkout(state)
            and state.get("state") == "pass" and not state.get("merged")
            and bool(state.get("merge_note") or state.get("no_merge"))
            and not state.get("scratch") and worktrees.provably_final(state)
            and retention.expired(state.get("finished_at"), now, GC_AGE))


def _retry_kept_old_run(directory, state, now, paths, left, *, automatic):
    """Retry saving a kept checkout during automatic old-run expiry when no dedicated worktree
    retry pass (`ended-worktree` or `unmerged-worktree`) covers it."""
    if not automatic or worktrees.merged_delivery(state):
        return False
    tree = own_tree(state)
    if tree is None or str(tree) in left or not clearable(tree):
        return False
    return not (_ended_worktree_eligible(directory, state, now, paths, left)
                or _unmerged_pass_due(directory, state, now))


def throwaway_run_eligible(directory, state, now, age, paths):
    """Whether `directory` holds a throwaway run eligible for whole removal."""
    return (isinstance(state, dict)
            and directory.parent == config.RUNS
            and state.get("run_id") == directory.name
            and retention.throwaway(state.get("repo"))
            and retention.expired(state.get("finished_at") or state.get("started_at"), now, age)
            and not state.get("pending_inbox") and not state.get("handback_pending")
            and not retention.writer_active(state) and not retention.busy(directory, paths)
            and retention.safe(directory)
            and not record.writing(directory) and not scratch_lives(directory))


def _small_log(path, info, fragments):
    # A gzip header alone can cost a fragment. Count allocated space even for sparse logs.
    blocks = getattr(info, "st_blocks", None)
    if not info.st_size or blocks == 0:
        return True
    if blocks is None or blocks < 0:
        return False
    if info.st_dev not in fragments:
        try:
            fragments[info.st_dev] = os.statvfs(path).f_frsize or 0
        except (OSError, AttributeError, NotImplementedError):
            fragments[info.st_dev] = 0
    return blocks * 512 <= fragments[info.st_dev]


def gc_candidates(now=None, *, automatic=False, kept=None):
    """Incremental read-only planner shared by dry-run and collection."""
    now = time.time() if now is None else now
    pressure = disk_pressure()
    age = retention.PRESSURE_AGE if pressure else GC_AGE
    held = set()
    paths = retention.process_paths(held=held)
    left_ledger = _read_leftovers()
    left = left_ledger or {}
    fragments = {}
    yield from gone_jobs(now)
    for directory in retention.children(config.RUNS):
        candidates = []
        state = retention.read_json(directory / "run.json")
        if not state or state.get("run_id") != directory.name:
            continue
        # A run of a throwaway repo under ~/.agentkit/tmp is the smoke suite's own: its
        # checkout is gone, it is on nobody's list and it names no project, so the whole
        # record goes once it is old enough -- that is how the menu stays free of them
        # without anybody tidying up by hand.
        if throwaway_run_eligible(directory, state, now, age, paths):
            yield {"action": "remove", "kind": "throwaway-run", "path": str(directory),
                   "run": str(directory), "throwaway": True,
                   "state_identity": retention.fingerprint(directory / "run.json")}
            continue
        if uncertain_checkout(state):
            continue
        # One age for the directory itself. A seat that still exists keeps its
        # runs however old they are; the seat is what they belong to. Pending
        # hand-backs and cards are not consulted: with the session gone there is
        # no seat left to tell, and the directory goes with them untold.
        interrupted = idle_interrupted(state, now)
        if ((interrupted or run_aged_out(directory, state, now))
                and not retention.writer_active(state) and not retention.busy(directory, paths)
                and not record.writing(directory) and not scratch_lives(directory)
                and retention.safe(directory)):
            try:
                retry_kept = _retry_kept_old_run(directory, state, now, paths, left,
                                                 automatic=automatic)
                scope = old_run_scope(directory, state, paths, held, retry_kept=retry_kept)
            except OSError:
                continue
            if scope:
                if automatic and not _expired_checkout_eligible(directory, state):
                    continue
                undated = not interrupted and run_timestamp(state) is None
                try:
                    entries = run_entries(directory) if undated else None
                    identity = retention.fingerprint(directory / "run.json")
                except OSError:
                    continue
                tree = old_run_tree(state, left) if scope == "whole" else None
                pushed = pushed_branch(state) if tree is not None else None
                scratch, scratch_why = (
                    old_run_scratch(state, left_ledger) if scope == "whole" else (None, None))
                yield {"action": "remove", "kind": "old-run", "path": str(directory),
                       "run": str(directory), "whole": True, "final": not interrupted,
                       "interrupted_at": interrupted,
                       "undated": undated,
                       "state_identity": identity,
                       **({"entries": entries} if undated else {}),
                       **({"retry_save": True} if retry_kept and kept_checkout(state) else {}),
                       **({"remote_branch": pushed[1],
                           "remote_tree": str(tree)} if pushed else {}),
                       **({"scratch_output": str(scratch),
                           **({"scratch_uncertain": scratch_why} if scratch_why else {})}
                          if scratch is not None else {})}
                continue
        # The seat reads result.md. The local branch stays: a run that never
        # pushed holds its only copy there.
        if _ended_worktree_eligible(directory, state, now, paths, left):
            pushed = pushed_branch(state)
            yield {"action": "remove", "kind": "ended-worktree", "path": str(state["worktree"]),
                   "run": str(directory), "loose": True, "final": True,
                   "state_identity": retention.fingerprint(directory / "run.json"),
                   **({"retry_save": True} if kept_checkout(state) else {}),
                   **({"remote_branch": pushed[1]} if pushed else {})}
        if (not worktrees.merged_delivery(state)
                or not worktrees.provably_final(state)
                or state.get("pending_inbox") or state.get("handback_pending")
                or retention.writer_active(state) or retention.busy(directory, paths)
                or record.writing(directory) or not collectible_worktree(directory, state)):
            continue
        wt = Path(state["worktree"])
        if retention.busy(wt, paths):
            continue
        identity = retention.fingerprint(directory / "run.json")
        if retention.present(wt) and str(wt) not in left:
            candidates.append({"action": "remove", "kind": "merged-worktree", "path": str(wt),
                               "run": str(directory), "final": True, "state_identity": identity})
        # Keep task, result, prompts, final answers and arbitrary attachments in place. Only
        # known generated streams are compressed, losslessly, beside their original paths.
        # A provably final run does not wait for those streams to go quiet.
        # The fingerprint on the stream itself still has to match.
        snapshot = retention.tree(directory)
        for value, fingerprint in (snapshot or {}).items():
            path = Path(value)
            source = retention.claim_source(path)
            target = source or path
            relative = target.relative_to(directory).as_posix()
            generated = re.fullmatch(r"log\.txt|round-[0-9]+/donewhen\.log|"
                                     r"round-[0-9]+/(?:executor|reviewer)(?:-[A-Za-z0-9_-]+)?/"
                                     r"(?:events\.jsonl|stderr\.log|stdout\.log)", relative)
            if not generated or not retention.safe(path):
                continue
            try:
                info = path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            dest = target.with_name(target.name + ".gz")
            if source is not None:
                if not retention.present(dest):
                    continue
                if not (retention.same_archive(path, dest) or not retention.present(source)):
                    continue
            elif retention.present(dest):
                if not retention.same_archive(path):
                    continue
            elif automatic and value + ".gz.part" not in snapshot and _small_log(path, info, fragments):
                continue
            candidates.append({"action": "compress", "kind": "merged-log", "path": str(path),
                               "run": str(directory), "final": True,
                               "state_identity": identity, "identity": fingerprint})
        yield from candidates
    if retention.safe(config.JOBS):
        for directory in retention.children(config.JOBS):
            job = jobs.read_job_safely(directory)
            finished = (job or {}).get("finished_at")
            if (not job or not isinstance(job.get("tasks"), list) or not job["tasks"]
                    or not all(task.get("state") in jobs.JOB_TERMINAL for task in job["tasks"])
                    or not retention.expired(finished, now, age)
                    or job.get("handback_pending")
                    or retention.writer_active(job) or retention.busy(directory, paths)
                    or retention.present(directory / "job.tmp")):
                continue
            yield {"action": "remove", "kind": "finished-job", "path": str(directory),
                   "job": str(directory),
                   "state_identity": jobs.job_fingerprint(directory)}
    yield from retention.ephemeral_plan(now, pressure, paths)
    yield from left_scratch()
    yield from stale_worktrees(now, paths, automatic=automatic, kept=kept)
    yield from stale_seat_files(now)
    yield from stale_model_reports()
    yield from retention.harness_plan()
    yield from stale_tmp_entries(now, automatic=automatic)
    yield from stale_repo_tmp_entries(now)
    yield from stale_home_entries(now, automatic=automatic)
    yield from stale_conversations(now)


def gc_plan(now=None, *, automatic=False, kept=None):
    return list(gc_candidates(now, automatic=automatic, kept=kept))


def _stale(stamp, now, interval):
    return not (type(stamp) in (int, float) and now - interval < stamp <= now)


def gc_due():
    """A full disk is the tick's to clear, never a starting run's: a pass reads every record
    (5 minutes in the median of 39 starts in a week, 30 at most), and while the disk stays near
    its limit every start would hold its place for one."""
    last = retention.read_json(config.STATE / "gc.json") or {}
    at, now = last.get("started_at"), time.time()
    every = HOUSEKEEPING_INTERVAL if disk_pressure() else GC_INTERVAL
    if _stale(at, now, every):
        return True
    # Hourly disk-pressure passes advance started_at without packing; once packed_at is a day
    # old, collection is due again even after pressure ends.
    return "packed_at" in last and _stale(last["packed_at"], now, GC_INTERVAL)


def known_repos():
    """(checkout, common git dir) per Git store ak knows: ~/code, ~/agentkit, seats and runs."""
    base = sorted(orch.checkouts())
    extra = {Path(path) for path in (
        *(rec.get("repo") for rec in config.session_records().values()),
        *(seat.get("path") for seat in orch.sessions()),
        *((retention.read_json(d / "run.json") or {}).get("repo")
          for d in retention.children(config.RUNS)),
    ) if isinstance(path, str) and path}
    seen, found = set(), []
    for repo in (*base, *sorted(extra)):
        dirs = orch.git_dirs(repo)
        if dirs and dirs[0] not in seen:
            seen.add(dirs[0])
            found.append((repo, dirs[0]))
    return found


def _clear_pack_leftovers(common):
    """Remove day-old leftovers a SIGKILLed repack or commit-graph write leaves behind."""
    cutoff = time.time() - GC_INTERVAL
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        objects = os.open(common / "objects", flags)
    except OSError:
        return
    try:
        for sub, match in (("info", lambda n: n == "commit-graph.lock"),
                           ("pack", lambda n: n.startswith(".tmp-"))):
            try:
                fd = os.open(sub, flags, dir_fd=objects)
            except OSError:
                continue
            try:
                for name in os.listdir(fd):
                    if not match(name):
                        continue
                    try:
                        st = os.lstat(name, dir_fd=fd)
                        if stat.S_ISREG(st.st_mode) and st.st_mtime <= cutoff:
                            os.unlink(name, dir_fd=fd)
                    except OSError:
                        continue
            finally:
                os.close(fd)
    finally:
        os.close(objects)


def _record_unlocked(message, caller):
    """Append one collection line after releasing the pass's lock on STATE."""
    try:
        with retention.reading(config.STATE, directory=True) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            record_gc(message)
    except OSError:
        pass
    caller(message)


def _repack_deferral(git, options, objects):
    # Git writes the new pack before dropping the old one. A second copy is an estimate:
    # compression can change and other writers can take space during the rewrite.
    try:
        counts = gitcall.run_capped([*git, "count-objects", "-v"], gitcall.local_cap(), **options)
    except subprocess.TimeoutExpired:
        return "git count-objects timed out"
    if counts.returncode:
        return f"git count-objects failed (exit {counts.returncode})"
    needed = 0
    for key in (b"size", b"size-pack"):
        values = re.findall(rb"^" + key + rb": (.*)$", counts.stdout, re.MULTILINE)
        if len(values) != 1 or not re.fullmatch(rb"[0-9]{1,20}", values[0]):
            return f"git count-objects gave no reliable {key.decode()}"
        needed += int(values[0])
    disk = host.disk_use(objects)
    if disk is None or not 0 <= disk[0] <= disk[1] < float("inf"):
        return "free space unknown"
    free = (disk[1] - disk[0]) * 1024
    if free < needed:
        return f"only {int(free)} KiB free for {needed} KiB of objects"


def pack_repositories(report):
    """Pack every Git store ak knows at the lowest priority, in use or not."""
    clean = {key: value for key, value in config.child_env().items()
             if not key.startswith("GIT_")}
    for repo, common in known_repos():
        try:
            gitcall.no_auto_gc(repo)
            _clear_pack_leftovers(common)
            env = {**clean,
                   "GIT_CEILING_DIRECTORIES": os.fsdecode(os.path.dirname(os.path.abspath(repo)))}
            options = {"stdin": subprocess.DEVNULL, "env": env}
            git = ["nice", "-n", "19", "git", "-C", str(repo),
                   "-c", "pack.threads=1", "-c", "pack.windowMemory=256m"]
            if why := _repack_deferral(git, options, common / "objects"):
                report(f"WARN git repack deferred in {repo}: {why}")
                continue
            for args in PACK_COMMANDS:
                cmd = [*git, *args]
                if args[0] == "commit-graph":
                    result = gitcall.run_capped(cmd, gitcall.local_cap(), **options)
                else:
                    result = subprocess.run(cmd, capture_output=True, **options)
                if result.returncode != 0:
                    report(f"WARN git {args[0]} failed in {repo} (exit {result.returncode})")
                    break
            else:
                report(f"gc: packed {repo}")
        except (OSError, config.Error, subprocess.SubprocessError) as exc:
            report(f"WARN git pack could not run in {repo}: {exc}")


def schedule_gc(log):
    """Keep filesystem scans off the menu and health tick; concurrent workers share a lock."""
    # Do not repeatedly spawn a collector on platforms/filesystems where its read-only
    # primitives cannot work. This probe neither creates nor changes state.
    try:
        with retention.reading(config.STATE, directory=True):
            pass
    except OSError:
        return
    if not gc_due():
        return
    try:
        subprocess.Popen([sys.executable, "-m", "agentkit.retention", "collect"],
                         cwd=config.REPO, env=owner.unmarked(config.child_env()),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        log(f"WARN could not start retention: {exc}")


def record_gc(message):
    """Bounded local audit trail, called only while collection holds the state lock."""
    path, previous = config.STATE / "gc.log", config.STATE / "gc.log.1"
    if any(retention.present(p) and not retention.safe(p) for p in (path, previous)):
        raise OSError("unsafe collection log")
    line = gitcall.shown(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n").encode()
    if retention.present(path) and path.stat().st_size + len(line) > GC_LOG_LIMIT:
        path.replace(previous)
    with path.open("ab") as output:
        output.write(line)


def systemd(tool, *args):
    return subprocess.run([tool, *args], stdin=subprocess.DEVNULL, capture_output=True,
                          encoding="utf-8", errors="replace", env=orch.bus_env(), timeout=5)


def systemctl(*args):
    return systemd("systemctl", "--user", *args)


def forget_failed_units(report):
    """Forget day-old failures only after no unconcluded run can need their OOM evidence."""
    if not orch.user_manager():
        return
    try:
        with retention.reading(config.RUNS, directory=True) as fd:
            directories = [config.RUNS / name for name in os.listdir(fd)]
    except OSError:
        return                  # an unlistable run store is no proof that no run holds a scope
    held = set()
    for directory in directories:
        state = retention.read_json(directory / "run.json")
        if state is None:
            if retention.present(directory / "run.json"):
                return          # an unreadable record may still name the failed scope
        elif state.get("state") not in record.ENDED:
            held.update(turns._scope_units(state.get("scope")))

    try:
        listed = systemctl("list-units", "--failed", "--no-legend", "--plain", "--no-pager",
                           "agentkit-*")
    except (OSError, subprocess.SubprocessError):
        return
    if listed.returncode:
        return
    for line in listed.stdout.splitlines():
        unit = line.split()[0] if line.strip() else ""
        if not unit.startswith("agentkit-") or unit in held:
            continue
        try:
            shown = systemctl("show", unit, "-p", "ActiveState", "-p",
                              "StateChangeTimestampMonotonic")
            if shown.returncode:
                continue
            fields = dict(line.split("=", 1) for line in shown.stdout.splitlines() if "=" in line)
            # Both clocks count microseconds/seconds since this boot, without date parsing
            # or wall-clock adjustments making a recent failure look old.
            changed = int(fields.get("StateChangeTimestampMonotonic", "0")) / 1_000_000
            if (fields.get("ActiveState") != "failed"
                    or not retention.expired(changed, time.monotonic(), retention.EPHEMERAL_AGE)):
                continue
            if systemctl("reset-failed", unit).returncode == 0:
                report(f"gc: reset-failed {unit}")
        except (OSError, ValueError, subprocess.SubprocessError):
            continue


def stop_test_units(report):
    """Stop every unit in an `agentkit-test…` slice that has been active for a day.

    No suite runs that long, so such a unit outlived the suite that started it, however that
    suite ended.  Each unit's own age decides, never the slice's: two suites share the slice
    names.  Slices are not listed, as stopping one stops a neighbour's fresh units with it.
    """
    if not orch.user_manager():
        return
    try:
        listed = systemctl("list-units", "--no-legend", "--plain", "--no-pager",
                           "--type=service,scope", "--state=active")
        units = [line.split()[0] for line in listed.stdout.splitlines() if line.strip()]
        if listed.returncode or not units:
            return
        shown = systemctl("show", "-p", "Id", "-p", "Slice", "-p",
                          "ActiveEnterTimestampMonotonic", *units)
    except (OSError, subprocess.SubprocessError):
        return
    if shown.returncode:
        return
    for block in shown.stdout.split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        try:
            entered = int(fields.get("ActiveEnterTimestampMonotonic", "0")) / 1_000_000
            if (not fields.get("Slice", "").startswith("agentkit-test")
                    or not retention.expired(entered, time.monotonic(), TEST_UNIT_AGE)):
                continue
            # --no-block: a unit ignoring SIGTERM holds a blocking stop past the timeout.
            if systemctl("stop", "--no-block", fields["Id"]).returncode == 0:
                report(f"gc: stopped {fields['Id']}, a test suite's unit a day old")
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            continue


def stop_ended_logins(log):
    """Have logind kill every login of ak's user that ended a day ago and still runs something.

    Only on ak's server with a user manager: there ak's own tmux server and seats live in
    `agentkit.slice`, never in a login, so what an ended login still runs was started by hand
    and left.  logind abandons a login's scope the moment the login ends, so the scope's last
    state change is that moment.  logind began stopping the login then, so `terminate-session`
    now does nothing and answers 0; `kill-session` reaches the scope, with SIGKILL since a day
    was grace enough and a leftover server may catch TERM.  The pids read only name what ran:
    the kill is the whole login's.
    """
    # install.sh stamps `installed-at` on a server and records the server's alias on a client;
    # with no user manager, seats start plainly, inside the login that opened them
    if (config.server_alias() or not (config.STATE / "installed-at").exists()
            or not orch.user_manager()):
        return
    try:
        listed = systemd("loginctl", "list-sessions", "--no-legend")
        logins = [words[0] for words in map(str.split, listed.stdout.splitlines())
                  if len(words) > 1 and words[1] == str(os.getuid())]
        if listed.returncode or not logins:
            return
        shown = systemd("systemctl", "show", "-p", "Id", "-p", "SubState", "-p", "ControlGroup",
                        "-p", "StateChangeTimestampMonotonic",
                        *(f"session-{login}.scope" for login in logins))
    except (OSError, subprocess.SubprocessError):
        return
    if shown.returncode:
        return
    now = time.monotonic()
    for block in shown.stdout.split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        try:
            ended = int(fields.get("StateChangeTimestampMonotonic", "0")) / 1_000_000
            if (fields.get("SubState") != "abandoned"
                    or not retention.expired(ended, now, ENDED_LOGIN_AGE)
                    or not (pids := host.cgroup_pids(fields["ControlGroup"]))):
                continue
            ran = orch.processes() or {}     # before the stop, which takes its processes along
            commands = "; ".join(" ".join(ran[pid][1]) if pid in ran else str(pid) for pid in pids)
            login = fields["Id"].removeprefix("session-").removesuffix(".scope")
            if systemd("loginctl", "kill-session", "--signal=SIGKILL", login).returncode == 0:
                log(f"stopped login {login}, ended {orch.span(now - ended)} ago, "
                    f"still running: {commands}")
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            continue


def _gc_stamp_safe(stamp):
    return retention.safe(config.STATE) and not any(
        retention.present(p) and not retention.safe(p)
        for p in (stamp, stamp.with_suffix(".tmp")))


def _write_gc_stamp(stamp, data):
    """Write gc.json when safe; return False when out of space so it can retry after cleanup."""
    if not _gc_stamp_safe(stamp):
        return False
    try:
        config._write_json(stamp, data)
        return True
    except OSError as exc:
        if exc.errno not in SPACE_ERRNOS:
            raise
        tmp = stamp.with_suffix(".tmp")
        if retention.present(tmp) and retention.safe(tmp):
            try:
                tmp.unlink()
            except OSError:
                pass
        return False


def _free_space():
    try:
        disk = host.disk_use(config.HOME)
        return "unknown" if disk is None else f"{int(disk[1] - disk[0])} MiB free"
    except Exception:  # A failed measurement must never prevent collection.
        return "unknown"


def remove_tmp_entry(path, kind, *, automatic, identity=None, guard=None):
    # An earlier removal can let another process open a later target or start a live session.
    if identity is None:
        return False

    def eligible():
        paths, table = tmp_processes()
        if paths is None or table is None:
            return None
        rules = tmp_harness_rules(table)
        observed = {}
        why, _ = tmp_top_stale(path, time.time(), paths, rules, automatic=automatic,
                               observe=observed.__setitem__, expected=identity)
        if (why is None or path not in observed or path.is_symlink()
                or retention._stat_fingerprint(observed[path]) != identity):
            return None
        return observed

    if kind != "tmp-entry":
        paths, table = tmp_processes()
        if paths is None or table is None:
            return False
        for rule in tmp_harness_rules(table):
            if remove := rule(path, time.time(), paths, kind=kind, expected=identity):
                return not path.is_symlink() and remove(guard=guard) and not retention.present(path)
        return False
    if stat.S_ISREG(identity[2]):
        return retention.remove_tmp_file(path, identity, guard=guard,
                                         check=lambda: eligible() is not None)
    observed = eligible()
    return (observed is not None and stat.S_ISDIR(observed[path].st_mode)
            and _remove_observed(path, observed, guard=guard) and not retention.present(path))


def _remove_observed(root, observed, *, retry=None, best_effort=False, guard=None):
    """Remove only the entries observed before the final checks.

    Directories are never re-listed during deletion: each observed file or link is unlinked
    only if its stat fingerprint still matches, and each directory goes via `rmdir` so a
    concurrently created entry keeps the directory and everything above it.
    Best effort continues with siblings when a removal fails, never on a fingerprint mismatch.
    """
    if root == root.parent or not hasattr(os, "O_PATH") or not retention.safe(root):
        return False
    children = {path: [] for path, info in observed.items() if stat.S_ISDIR(info.st_mode)}
    for path in observed:
        if path != root:
            children[path.parent].append(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    changed = (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT, errno.ENOTDIR, errno.EISDIR, errno.ELOOP)

    # IN_MODIFY | IN_ATTRIB | IN_CLOSE_WRITE | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE
    activity = 0x1ce

    def watch_entry(queue, fd, events=0):
        # IN_MOVE_SELF stays armed on the folders we descend through.
        # Outside the tree, changes to siblings (e.g. in /tmp) are normal.
        return libc.inotify_add_watch(queue, f"/proc/self/fd/{fd}".encode(),
                                      ctypes.c_uint32(0x800 | events))

    event = struct.Struct("iIII")

    def unchanged():
        # Removing a folder retires its watch (IN_IGNORED). A permission
        # retry changes folder modes (IN_ISDIR | IN_ATTRIB), never file metadata.
        while True:
            try:
                events = os.read(queue, 4096)
            except BlockingIOError:
                return True
            offset = 0
            while offset < len(events):
                _, mask, _, size = event.unpack_from(events, offset)
                if mask not in (0x8000, 0x40000004):
                    return False
                offset += event.size + size

    def open_dir(path, parent):
        expected = retention._stat_fingerprint(observed[path])
        opened = os.open(path.name, flags, dir_fd=parent)
        same = False
        try:
            same = (watch_entry(queue, opened, activity) >= 0
                    and retention._stat_fingerprint(os.fstat(opened)) == expected)
            return opened if same else None
        finally:
            if not same:
                os.close(opened)

    links = {}

    def remove(path, parent):
        operation = os.rmdir if path in children else os.unlink
        original = retention._stat_fingerprint(observed[path])
        before = links.get(original, observed[path])

        def verified(folder, entry):
            # A folder may already have moved before we began watching it.
            if (not os.path.samestat(os.fstat(entry), before)
                    or os.readlink(f"/proc/self/fd/{entry}") != str(path)):
                return False

            def matches():
                # Check the name after the guard's lookups. Memory-mapped
                # writes can change the fingerprint without an IN_MODIFY event.
                info = os.lstat(path.name, dir_fd=folder)
                if path in children:
                    # Emptying a directory changes its times, size and link count.
                    return (os.path.samestat(info, before) and info.st_uid == before.st_uid
                            and info.st_mode == before.st_mode)
                return retention._stat_fingerprint(info) == retention._stat_fingerprint(before)

            # A save as the empty read returns consumes the IN_ONESHOT watch,
            # so disarm fails. A separate queue preserves the walk's watches.
            # Stay inside the root so unrelated siblings can't stop cleanup.
            target = entry if path == root else folder
            wd = watch_entry(oneshot, target, 0x80000000 | activity)
            return (wd >= 0 and (guard(matches) if guard else matches()) and unchanged()
                    and libc.inotify_rm_watch(oneshot, wd) == 0)

        entry = os.open(path.name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
        try:
            if not verified(parent, entry):
                return False
            try:
                operation(path.name, dir_fd=parent)
            except OSError as error:
                if best_effort and path != root:
                    return True
                # Re-raising inside the retry would let its traceback hold the inventory in a cycle.
                if (not isinstance(error, PermissionError) or retry is None
                        or not retry(operation, path, error.errno, verified)):
                    raise
            # Unlink changes the count and ctime of every other name. Only the
            # held inode can supply the new baseline for those names.
            if path not in children and before.st_nlink > 1:
                after = os.fstat(entry)
                if (after.st_nlink != before.st_nlink - 1 or after.st_mode != before.st_mode
                        or after.st_uid != before.st_uid or after.st_size != before.st_size
                        or after.st_mtime_ns != before.st_mtime_ns):
                    return False
                links[original] = after
            return True
        finally:
            os.close(entry)

    libc = ctypes.CDLL(None)
    if not hasattr(libc, "inotify_init1"):
        return False
    queue = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if queue < 0:
        return False
    parent_fd = fd = None
    oneshot = -1
    try:
        oneshot = libc.inotify_init1(os.O_CLOEXEC)
        if oneshot < 0:
            return False
        parent_fd = os.open(root.parent, flags)
        if watch_entry(queue, parent_fd) < 0:
            return False
        fd = open_dir(root, parent_fd)
        if fd is None:
            return False
        current = root
        while current != root or children[current]:
            if children[current]:
                child = children[current].pop()
                if child in children:
                    child_fd = open_dir(child, fd)
                    if child_fd is None:
                        return False
                    if not children[child]:
                        # Even a readable empty folder may deny lookup of "..".
                        os.close(child_fd)
                        if not remove(child, fd):
                            return False
                        continue
                    os.close(fd)
                    fd, current = child_fd, child
                elif not remove(child, fd):
                    return False
            else:
                up = os.open("..", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = up
                if not os.path.samestat(os.fstat(fd), observed[current.parent]) or not remove(current, fd):
                    return False
                current = current.parent
        os.close(fd)
        fd = None
        return remove(root, parent_fd)
    except OSError as exc:
        if exc.errno in changed:
            return False
        raise
    finally:
        os.close(queue)
        if oneshot >= 0:
            os.close(oneshot)
        if fd is not None:
            os.close(fd)
        if parent_fd is not None:
            os.close(parent_fd)


def _remove_run(directory):
    # Unlinking either lock lets a writer acquire a new one. From then on only
    # rmdir may remove the run, so anything the writer publishes survives.
    last = ("run.json", record.DELIVERY_LOCK, record.RECOVERY_LOCK)
    with retention.reading(directory.parent, directory=True) as parent:
        fd = os.open(directory.name, retention.read_flags(directory=True), dir_fd=parent)
        try:
            with os.scandir(fd) as entries:
                children = [entry for entry in entries if entry.name not in last]
            for entry in children:
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.name, dir_fd=fd)
                else:
                    os.unlink(entry.name, dir_fd=fd)
            for name in last:
                os.unlink(name, dir_fd=fd)
        finally:
            os.close(fd)
        os.rmdir(directory.name, dir_fd=parent)


def gc(report, automatic=False):
    """Apply the planner conservatively; changed, busy or unverifiable candidates stay put."""
    removed = []
    balked = set()     # a harness whose own way of ending a conversation failed this pass
    pack_due = False
    caller = report
    # Serialize passes on STATE without creating a lock file (dry-run never takes this lock),
    # leaving HOME's directory lock free for config writes (`config._config_lock`).
    try:
        with worktrees.removal_pass() as refused, retention.reading(config.STATE, directory=True) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if automatic:
                stamp = config.STATE / "gc.json"
                if not gc_due() or not _gc_stamp_safe(stamp):
                    return []
                def report(message):
                    try:
                        record_gc(message)
                    except OSError as exc:
                        if exc.errno not in SPACE_ERRNOS:
                            raise
                    caller(message)
                # Out-of-space errors writing gc.log or gc.json must not stop a pass from freeing
                # space; unsafe paths and any other error still abort before touching candidates.
                report("gc: automatic collection started")
                last = retention.read_json(stamp) or {}
                now = time.time()
                packed = last.get("packed_at")
                due = _stale(packed, now, GC_INTERVAL)
                stamp_data = {"started_at": now,
                              "packed_at": now if due else packed}
                stamped = _write_gc_stamp(stamp, stamp_data)
                if stamped:
                    pack_due = due
                before = _free_space()
                forget_failed_units(report)
                stop_test_units(report)
            jobs.forget_owner_words(report)
            for item in gc_candidates(automatic=automatic):
                path = Path(item["path"])
                if path in refused:
                    continue
                remote_branch_state = None
                try:
                    # the planner's own proof once more, now: a seat launched under the name,
                    # a wrapper or a run back in the checkout since, and it all stays
                    if item["kind"] == "seat-file":
                        done = collect_seat_file(path, time.time(), remove=True)
                    elif item["kind"] == "model-report":
                        if not model_report_stale(path):
                            continue
                        retention.remove(path)
                        done = True
                    elif item["kind"] == "conversation":
                        if item["harness"] in balked:
                            continue
                        try:
                            if "id" in item:
                                # its harness asked again now: one updated since stays, one
                                # whose store is reached through a link, and one a seat holds
                                idle = {"harness": item["harness"], "id": item["id"]}
                                done = end_conversation(
                                    item["harness"], item["id"], lambda *parts: all(
                                        map(retention.safe, parts)) and idle
                                    in idle_conversations(time.time() - RUN_DIR_AGE)
                                    and conversation_free(item["harness"], item["id"]))
                            else:
                                end_conversation(item["harness"], path,
                                                 lambda *parts: conversation_ends(item, *parts))
                                done = not retention.present(path)
                        except (OSError, subprocess.SubprocessError):
                            balked.add(item["harness"])    # one failure, not one per conversation
                            raise
                    elif item["kind"] in ("orphan-worktree", "unmerged-worktree"):
                        # A resume commits under the run's recovery lock: it lands before
                        # the second look, and the tree stays, or finds the tree gone.
                        directory = config.RUNS / path.name
                        recovery = directory / record.RECOVERY_LOCK
                        locked = retention.present(directory)
                        if locked and (
                                not retention.safe(directory)
                                or (retention.present(recovery) and not retention.safe(recovery))):
                            continue
                        with (record.recovery_lock(directory) if locked else nullcontext()):
                            if item.get("empty") and not orphan_empty(path):
                                continue
                            paths = retention.process_paths(own_locks=(recovery,) if locked else ())
                            known = _read_leftovers()
                            if known is None:
                                continue
                            rechecked = stale_worktree(path, time.time(), paths, known,
                                                       automatic=automatic)
                            if (not rechecked or rechecked["kind"] != item["kind"]
                                    or (item.get("empty") and not rechecked.get("empty"))):
                                continue
                            if item["kind"] == "unmerged-worktree":
                                state = retention.read_json(directory / "run.json") or {}
                                done = drop_tree(state, path, report, keep_branch=True,
                                                 run_dir=directory)
                                if done and not retention.present(path):
                                    remote_branch_state = state
                            elif rechecked.get("empty"):
                                # Atomic empty-directory removal: never recurse or fall back
                                # to clear_tree/left_behind if contents arrive after recheck.
                                with retention.reading(path.parent, directory=True) as parent:
                                    os.rmdir(path.name, dir_fd=parent)
                                done = True
                            else:
                                done = remove_orphan(path, report, known, automatic=automatic,
                                                     run_dir=directory if locked else None)
                    elif item["kind"] == "run-scratch":
                        clear_scratch(path)    # a maker gone stays gone: nothing to judge again
                        done = True
                    elif item["kind"] == "harness-entries":
                        done = retention.prune_harness(path)
                    elif item["kind"] == "home-entry":
                        partial = []
                        try:
                            done = remove_home_entry(path, partial, automatic=automatic)
                        finally:
                            removed.extend(partial)
                            for child in partial:
                                report(f"gc: remove home-entry {child}")
                    elif item["kind"] == "tmp-entry" or item.get("tmp"):
                        done = remove_tmp_entry(path, item["kind"], automatic=automatic,
                                                identity=item.get("identity"), guard=item.get("guard"))
                    elif item["kind"] == "repo-tmp":
                        # A TMPDIR gc never sweeps: named once per pass, then left alone.
                        report(f"gc: {item['action']} {item['kind']} {path}{gc_why(item)}")
                        continue
                    elif item.get("throwaway") or item.get("whole"):
                        directory = Path(item["run"])
                        recovery = directory / record.RECOVERY_LOCK
                        delivery = directory / record.DELIVERY_LOCK
                        if (not retention.safe(directory)
                                or any(retention.present(lock) and not retention.safe(lock)
                                       for lock in (recovery, delivery))):
                            continue
                        # Only our own lock creation can be discounted from the directory mtime.
                        # A writer can still publish between exclusive creation and flock.
                        undated = item.get("undated", False)
                        first_recovery = undated and not recovery.exists()
                        first_delivery = undated and not delivery.exists()
                        mtime = (directory.lstat().st_mtime
                                 if first_recovery or first_delivery else None)
                        with (record.recovery_lock(directory, create_only=first_recovery),
                              handback.delivery_lock(directory, wait=False,
                                                     create_only=first_delivery) as delivery_held):
                            if not delivery_held:
                                continue
                            state = retention.read_json(directory / "run.json")
                            if retention.fingerprint(directory / "run.json") != item["state_identity"]:
                                continue
                            held = set()
                            paths = retention.process_paths(own_locks=(recovery, delivery), held=held)
                            if item.get("throwaway"):
                                # A write can land between reading the record and fingerprinting it.
                                age = retention.PRESSURE_AGE if disk_pressure() else GC_AGE
                                if not throwaway_run_eligible(directory, state, time.time(), age, paths):
                                    continue
                            if item.get("whole"):
                                if (retention.writer_active(state or {})
                                        or retention.busy(directory, paths)
                                        or record.writing(directory)
                                        or scratch_lives(directory)
                                        or not state or uncertain_checkout(state)):
                                    continue
                                if undated and item.get("entries") != run_entries(directory):
                                    continue
                                # A resume can finish between reading the record and fingerprinting it.
                                now = time.time()
                                if not (run_aged_out(directory, state, now, mtime)
                                        if item["final"] else item["interrupted_at"]
                                        == idle_interrupted(state, now)):
                                    continue
                                left = leftovers()
                                retry_kept = _retry_kept_old_run(
                                    directory, state, now, paths, left, automatic=automatic)
                                scope = old_run_scope(directory, state, paths, held,
                                                      retry_kept=retry_kept)
                                if not scope:
                                    continue
                                # Automatic expiry leaves unmerged local branches alone so saved
                                # drafts survive; merged deliveries only drop theirs when this
                                # pass actually took the checkout under lock.
                                keep_branch = automatic and not worktrees.merged_delivery(state)
                                tree = own_tree(state)
                                if scope == "missing" or (
                                        automatic and scope == "whole" and tree is not None
                                        and str(tree) in left and _present_state(tree) is False):
                                    if worktrees.stop_checkout(
                                            state, report, keep_branch=keep_branch,
                                            run_dir=directory, missing_only=True,
                                            automatic=automatic) is None:
                                        continue
                                elif scope == "whole":
                                    if automatic and not _expired_checkout_eligible(directory, state):
                                        continue
                                    # The record naming this checkout and branch is going.
                                    # Never retry a tree already reported as left behind.
                                    remote_tree = old_run_tree(state, left)
                                    if tree is not None and str(tree) in left:
                                        if not automatic and not keep_branch:
                                            worktrees.drop_local_branch(state.get("repo"), state.get("branch"),
                                                                        report)
                                    else:
                                        dropped = drop_tree(state, tree, report, keep_branch=keep_branch,
                                                            with_run=True, run_dir=directory,
                                                            automatic=automatic)
                                        if dropped is None or (keep_branch and not dropped
                                                               and kept_checkout(state)):
                                            continue
                                    if remote_tree is not None and not retention.present(remote_tree):
                                        remote_branch_state = state
                            _remove_run(directory)
                            done = not retention.present(directory)
                    elif "run" not in item and "job" not in item:
                        done = retention.remove_ephemeral(item)
                    elif item["kind"] == "gone-job":
                        # judged again under the lock a resume writes the receipt under
                        directory = Path(item["job"])
                        if not retention.safe(directory):
                            continue
                        # Automatic collection keeps unmerged work as expiry does; manual drops it.
                        keep = ((lambda state: not worktrees.merged_delivery(state)) if automatic
                                else kept_checkout)
                        done = stop.stop_job(
                            directory, keep=keep, why=item["why"], say=lambda _line: None,
                            only_if=lambda job: job_aged_out(directory, job, time.time()))
                    elif "job" in item:
                        directory = Path(item["job"])
                        recovery = directory / record.RECOVERY_LOCK
                        if (not retention.safe(directory)
                                or (retention.present(recovery) and not retention.safe(recovery))):
                            continue
                        with record.recovery_lock(directory):
                            job = jobs.read_job_safely(directory)
                            tasks = (job or {}).get("tasks")
                            if (jobs.job_fingerprint(directory) != item["state_identity"]
                                    or retention.writer_active(job or {})
                                    or not isinstance(tasks, list) or not tasks
                                    or not all(task.get("state") in jobs.JOB_TERMINAL for task in tasks)
                                    or retention.busy(directory, retention.process_paths(own_locks=(recovery,)))):
                                continue
                            retention.remove(directory, directory=True)
                            done = not directory.exists()
                    else:
                        directory = Path(item["run"])
                        recovery = directory / record.RECOVERY_LOCK
                        if (not retention.safe(directory)
                                or (retention.present(recovery) and not retention.safe(recovery))):
                            continue
                        with record.recovery_lock(directory):
                            state = retention.read_json(directory / "run.json")
                            # Final and the loop gone: do not wait for the fingerprint
                            # taken while planning. Anything that has started again stays.
                            same = (item.get("final") and worktrees.provably_final(state or {})) or (
                                retention.fingerprint(directory / "run.json") == item["state_identity"])
                            worktree = (state or {}).get("worktree")
                            if (not same or retention.writer_active(state or {})
                                    or not worktrees.provably_final(state or {})):
                                continue
                            paths = retention.process_paths(own_locks=(recovery,))
                            if (retention.busy(directory, paths)
                                    or (isinstance(worktree, str) and retention.busy(Path(worktree), paths))
                                    or (not item.get("loose") and (
                                        not worktrees.merged_delivery(state)
                                        or not collectible_worktree(directory, state)))):
                                continue
                            if item["action"] == "compress":
                                done = retention.compress(path, item["identity"])
                            elif item.get("loose") and not ended_worktree_due(directory, state, time.time()):
                                continue
                            else:
                                had_tree = retention.present(path)
                                done = drop_tree(state, path, report, keep_branch=bool(item.get("loose")),
                                                 run_dir=directory, automatic=automatic)
                                if done and had_tree and not retention.present(path):
                                    remote_branch_state = state
                    if done:
                        removed.append(item["path"])
                        report(f"gc: {item['action']} {item['kind']} {path}{gc_why(item)}")
                        if remote_branch_state is not None:
                            drop_remote_branch(remote_branch_state, report)
                except (config.Error, OSError, ValueError, TypeError, AttributeError, KeyError,
                        subprocess.SubprocessError) as exc:
                    report(f"gc: kept {path}: {exc}")
            with suppress(OSError):
                _prune_leftovers()
            if automatic:
                after = _free_space()
                try:
                    if not stamped and _write_gc_stamp(stamp, stamp_data):
                        pack_due = due
                finally:
                    report(f"gc: automatic sweep finished · {before} before, {after} after")
                    with suppress(Exception):  # Neither the simulation nor its log may prevent packing.
                        if simulated := readings.simulated_reserve(now, DISK_FLOOR_MB):
                            reserve, days = simulated
                            report(f"gc: simulated reserve {reserve} MiB · comparable samples on {days} of 7 days")
    except (OSError, BlockingIOError):
        pass                           # another tick owns collection, or ownership is uncertain
    if pack_due:
        pack_repositories(lambda message: _record_unlocked(message, caller))
    return removed


def sweep_merged_state(directory, paths, left, *, allow_missing=False, check_run=False):
    """The run record when `directory` owns a merged worktree `ak run gc` may sweep, else None."""
    if directory.parent != config.RUNS:
        return None
    recovery = directory / record.RECOVERY_LOCK
    if retention.present(recovery) and not retention.safe(recovery):
        return None
    state = retention.read_json(directory / "run.json")
    if (not state or state.get("run_id") != directory.name or not worktrees.merged_delivery(state)
            or kept_checkout(state) or retention.writer_active(state)
            or not worktrees.provably_final(state) or record.writing(directory)):
        return None
    repo, worktree = state.get("repo"), state.get("worktree")
    if (not isinstance(repo, str) or not repo or not isinstance(worktree, str)
            or Path(worktree) != config.WT / directory.name or Path(repo) == Path(worktree)):
        return None
    wt = Path(worktree)
    if (worktrees.under_code(wt) or retention.busy(wt, paths) or str(wt) in left
            or (check_run and retention.busy(directory, paths) and not worktrees.tree_missing(wt))):
        return None
    if retention.present(wt):
        if not retention.safe(wt):
            return None
    elif not allow_missing:
        return None
    return state


def _sweep_ready(item, path, *, own_locks=(), allow_missing=False, check_run=False, left=None):
    """Revalidate a planned sweep item against live process activity and current state."""
    if check_run and item["kind"] == "merged-worktree":
        own_locks = (*own_locks, *_run_locks(item["run"]))
    paths = retention.process_paths(own_locks=own_locks)
    left = leftovers() if left is None else left
    if item["kind"] == "merged-worktree":
        state = sweep_merged_state(Path(item["run"]), paths, left,
                                   allow_missing=allow_missing, check_run=check_run)
        return state if state is not None and Path(state["worktree"]) == path else None
    if item["kind"] == "smoke-sandbox":
        return True if str(path) not in left and retention.stale_sandbox(path, time.time(), paths) else None
    return None


def sweep_plan(now=None):
    """What `ak run gc` takes past the collector's proofs: every merged checkout, and
    every `smoke-*` a day old.  Read-only; the dry run prints it.

    The collector's merged-worktree candidate needs a clean tree and a registration git
    still lists.  A merged run whose tree holds an ignored build directory, or whose repo
    was cloned afresh, never qualifies, and 166 of them sat on the host that way.  A run
    that is `pass` and merged has delivered: its checkout goes, whatever it holds and
    whatever repository it came from, as long as it is this run's own registered path
    under ~/.agentkit/wt, its loop is gone and nobody is in it.  Never ~/code, never the
    repo itself, never a symlink.
    """
    now = time.time() if now is None else now
    paths = retention.process_paths()
    left = leftovers()
    found = []
    for directory in retention.children(config.RUNS):
        state = sweep_merged_state(directory, paths, left)
        if state is not None:
            found.append({"action": "remove", "kind": "merged-worktree",
                          "path": str(Path(state["worktree"])), "run": str(directory)})
    found.extend(item for item in retention.stale_sandboxes(now, paths)
                 if item["path"] not in left)
    return found


def tree_bytes(path):
    """What a tree occupies on disk, a link counted as a link: what removing it gives back."""
    total = 0
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            try:
                total += os.lstat(os.path.join(root, name)).st_blocks * 512
            except OSError:
                pass
    return total


def size_words(count):
    """`16.0 GB`, `220.5 MB`: the space freed, the way `du -h` counts it."""
    for unit in ("B", "kB", "MB", "GB"):
        if count < 1024:
            break
        count /= 1024
    else:
        unit = "TB"
    return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"


def sweep(report):
    """Apply `sweep_plan` under the collector's lock: the items removed, `bytes` on each."""
    removed = []
    try:
        with worktrees.removal_pass() as refused, retention.reading(config.STATE, directory=True) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for item in sweep_plan():
                path = Path(item["path"])
                if path in refused:
                    continue
                try:
                    # Skip unsafe or busy items before walking them, then revalidate after
                    # sizing so edits or receipt updates during the walk still keep the tree.
                    if _sweep_ready(item, path) is None:
                        continue
                    size = tree_bytes(path)
                    known = _read_leftovers()
                    ready = None if known is None else _sweep_ready(item, path, left=known)
                    if ready is None:
                        continue
                except (KeyError, TypeError, OSError) as exc:
                    report(f"gc: kept {path}: {exc}")
                    continue
                try:
                    checkout = item["kind"] == "merged-worktree"
                    if checkout:
                        if worktrees.stop_checkout(
                                ready, report, run_dir=item["run"],
                                only_if=lambda _cur, own: _sweep_ready(
                                    item, path, own_locks=own,
                                    allow_missing=True, check_run=True) is not None) is None:
                            continue
                    else:
                        retention.remove(path, directory=True)
                except run.Stopped as exc:
                    # a stop is no verdict on the tree, and a record gone meanwhile is no
                    # removal made: neither is followed up by hand
                    report(f"gc: {item['kind']} {path}: {exc}")
                    continue
                except (KeyError, TypeError) as exc:
                    report(f"gc: kept {path}: {exc}")
                    continue
                except OSError as exc:
                    report(f"gc: kept {path}: {exc}")
                left = left_behind(path, report, run_dir=item.get("run"), cleared=checkout, known=known)
                if left is not False:
                    continue
                removed.append({**item, "bytes": size})
                report(f"gc: {item['action']} {item['kind']} {path}")
    except (OSError, BlockingIOError):
        pass                           # another tick owns collection, or ownership is uncertain
    return removed


def gc_why(item):
    """`: <reason>` after an item's path, where the planner gave one."""
    return f": {item['why']}" if item.get("why") else ""


def cmd_gc(argv):
    if argv:
        kept = {}
        if argv == ["--dry-run"]:
            plan = sweep_plan()
            listed = {item["path"] for item in plan}
            plan += [item for item in gc_plan() if item["path"] not in listed]
        elif sorted(argv) == ["--automatic", "--dry-run"]:
            plan = gc_plan(automatic=True, kept=kept)
        else:
            raise config.Error(command_help.COMMANDS["run gc"][0])
        automatic = "--automatic" in argv
        trees = {item["path"] for item in plan if item["kind"].endswith("-worktree")}
        estimated = []
        incomplete_plan = False
        for item in plan:
            # A record can change or vanish between selecting a run and visiting wt.
            kept.pop(item.get("run"), None)
            if automatic and item.get("retry_save"):
                incomplete_plan = True
                gitcall.tell(f"gc: would retry saving {item['kind']} {item['path']} "
                             "and remove it only if the save succeeds")
                continue
            estimated.append(item)
            gitcall.tell(f"gc: would {item['action']} {item['kind']} {item['path']}{gc_why(item)}")
            if scratch := item.get("scratch_output"):
                if why := item.get("scratch_uncertain"):
                    incomplete_plan = True
                    gitcall.tell(f"gc: may also remove scratch output {scratch} with this run ({why})")
                else:
                    estimated.append({"action": "remove", "kind": "old-run", "path": scratch})
                    gitcall.tell(f"gc: would also remove scratch output {scratch} with this run")
            if item.get("remote_branch") and item.get("remote_tree") not in trees:
                print(f"gc: would remove remote-branch {item['remote_branch']}: "
                      f"{REMOTE_BRANCH_IF}")
        counts = Counter()
        for wt, why, recorded in kept.values():
            if not recorded:
                counts[why] += 1
                why = f"no run record, {why}"
            path = terminal.plain(gitcall.shown(str(wt)), spaced=True)
            gitcall.tell(f"gc: would keep worktree {path}: {why}")
        if counts:
            groups = [f"{counts[why]} {why}" for why in ("recent", "may hold work", "unrecognized")
                      if counts[why]]
            print("gc: worktrees kept without a run record", *groups, sep=terminal.separator())
        if not plan:
            print("gc: no eligible artifacts")
        elif automatic:
            size, incomplete = file_blocks.estimate(estimated)
            incomplete = incomplete or incomplete_plan
            print(f"gc: {'incomplete ' if incomplete else ''}estimate of {size} bytes of file data. "
                  "The disk may gain less. Compressions excluded.")
        return 0
    # The sweep goes first, so every merged checkout and day-old sandbox `ak run gc` removes
    # is counted on the one line below; the collector's own pass then finds its logs to gzip.
    with worktrees.removal_pass() as refused:
        swept = sweep(gitcall.tell)
        removed = gc(gitcall.tell)
    if swept:
        trees = sum(item["kind"] == "merged-worktree" for item in swept)
        boxes = len(swept) - trees
        print(f"gc: removed {trees} merged worktree{'s' if trees != 1 else ''} and "
              f"{boxes} smoke sandbox{'es' if boxes != 1 else ''}, "
              f"{size_words(sum(item['bytes'] for item in swept))} freed")
    elif not removed and not refused:
        print("gc: no eligible artifacts")
    return 0


def run_entries(directory):
    """Direct entries only, including a result replaced or extended under the same name."""
    with retention.reading(directory, directory=True) as fd:
        return {name: retention.fingerprint(directory / name)
                for name in os.listdir(fd)
                if name not in (record.RECOVERY_LOCK, record.DELIVERY_LOCK)}


def run_timestamp(state):
    stamps = []
    for key in ("finished_at", "started_at"):
        value = state.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            stamps.append(value)
    return max(stamps, default=None)


def run_aged_out(directory, state, now, mtime=None):
    """Whether this run is final and its directory old enough to collect.

    The clock is the run's own, newest of when it started and when it finished.
    A directory with neither falls back to the newest mtime of the directory
    and its non-lock entries, so an in-place write like a seat notice still
    counts as recent activity.
    """
    if not worktrees.provably_final(state):
        return False
    when = run_timestamp(state)
    if when is None:
        try:
            stamps = [directory.lstat().st_mtime if mtime is None else mtime]
            with retention.reading(directory, directory=True) as fd:
                for name in os.listdir(fd):
                    if name not in (record.RECOVERY_LOCK, record.DELIVERY_LOCK):
                        stamps.append((directory / name).lstat().st_mtime)
            when = max(stamps)
        except OSError:
            return False
    return when <= now - RUN_DIR_AGE


def idle_interrupted(state, now):
    """The `interrupted_at` of a run interrupted longer than a run directory's age whose loop is
    gone, by its record alone; None for any other.  The old-run rule takes it as it takes an
    ended run of that age: nobody resumed it in a month."""
    when = (state or {}).get("interrupted_at")
    if (state and state.get("state") == "interrupted" and isinstance(when, (int, float))
            and not isinstance(when, bool) and when <= now - RUN_DIR_AGE and worktrees.pid_gone(state)):
        return when
    return None


def gone_jobs(now):
    """A stop for every job `job_aged_out` says nobody is coming back for.  Planned before any
    run goes: the old-run rule's removal of a task's run would take its last write with it."""
    if not retention.safe(config.JOBS):
        return
    for directory in retention.children(config.JOBS):
        job = jobs.read_job_safely(directory)
        if job and isinstance(job.get("tasks"), list) and job_aged_out(directory, job, now):
            yield {"action": "stop", "kind": "gone-job", "path": str(directory),
                   "job": str(directory), "why": "the job's launcher gone and nothing "
                                                 f"written for {RUN_DIR_AGE // 86400} days"}


def job_aged_out(directory, job, now):
    """Whether this job's launcher is gone and nothing was written for a run directory's age,
    in its directory or that of any run of it (`jobs.job_runs`): nobody is coming back for it.
    A save left half done is a write like any other; a lock, which the stop takes, is not.  A
    link directly in any of those directories keeps the job: the stop writes there.
    """
    def quiet(top):
        return watch.run_last_write(top, skip=(".lock",)) <= now - RUN_DIR_AGE
    if jobs.reap_job(directory, job) or not quiet(directory):
        return False
    dirs = [directory, *(run_dir for run_dir, _ in jobs.job_runs(
        directory, job, read=lambda run_dir: retention.read_json(run_dir / "run.json")))]
    return (all(retention.safe(path) for top in dirs for path in (top, *retention.children(top)))
            and all(map(quiet, dirs)))


def session_lives(name):
    """Whether that seat still exists: its record, or a tmux session under the name.

    A missing or unreadable name is not proof the seat is gone. `None` — a run
    nobody's seat launched — is not a living session.
    """
    if not isinstance(name, str) or not name:
        return False
    try:
        if config.session_path(name).exists():
            return True
    except config.Error:
        return True
    try:
        return orch.find(name) is not None
    except (config.Error, OSError, TypeError, ValueError):
        return True
