"""The still-delivering part of a verified default-branch batch, recognized from snapshots.

`land.note` keeps a fresh passing batch's members and trees, in tested stack order, on its tested
tree's entry: `prefix` takes that order as recorded, never groups rebuilt from merge times.  It
waits, gates, reads and releases nothing itself, and its hint is never approval or test credit.
"""

from contextlib import ExitStack
import json
import os
import re
import stat

from . import config, deliver, gitcall, land, record, verification_history, waiter

LIMIT = 8 << 20     # bytes per snapshot
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
_ID = re.compile(r"(?!0+\Z)(?:[0-9a-f]{40}|[0-9a-f]{64})")   # a full lowercase Git ID, not zero
_RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")         # a run directory: one component
_FIELDS = ("at", "leader", "checks", "code", "tested")


def _id(value, width=None):
    return type(value) is str and bool(_ID.fullmatch(value)) and width in (None, len(value))


def _run(value):
    return type(value) is str and bool(_RUN.fullmatch(value))


def _time(value):
    return record.finite_number(value) and value > 0


def wait_budget(checkout, upstream, tip, duration, interval, now):
    """Return a test of whether another poll fits after `elapsed` seconds, or None.
    The last member can move as soon as we look, so charge everyone and credit only
    the later members."""
    if not (_time(duration) and _time(interval)):
        return None
    try:
        tree = verification_history.root(checkout, tip)
        if not tree:
            return None
        url = gitcall.git(checkout, "remote", "get-url", "origin")
        if not url:
            return None
        hint = pending(tree, deliver.merge_lock_path(url, upstream), now)
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, ValueError):
        return None
    if not hint:
        return None
    i, n, at = hint

    def fits(elapsed):
        age = now - at + elapsed
        return 0 <= age * n < duration and (age + interval) * n < (n - i) * duration

    return fits


def _stamp(info):
    identity = info.st_dev, info.st_ino, info.st_mode, info.st_uid
    # Other runs and logs can change a directory's contents without touching either record.
    if stat.S_ISDIR(info.st_mode):
        return identity
    return (*identity, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def pending(tree, turn, now):
    """The prefix hint for a default tip, or None unless the line's .green and the last
    member's run.json both stayed in place and unchanged through the two reads."""
    seen = []
    contents = {}
    uid = os.geteuid()

    def hold(name, parent, flags=0):
        fd = os.open(name, _READ | flags, dir_fd=parent)
        opened.callback(os.close, fd)
        info = os.fstat(fd)
        seen.append((parent, name, _stamp(info)))
        return fd, info

    def snapshot(parent, name, *folders):
        fd, info = hold(name, parent)
        if not (stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and any(part.st_uid == uid and not part.st_mode & 0o077 for part in (*folders, info))
                and info.st_size <= LIMIT):
            raise ValueError("no private regular file within the size limit")
        raw = os.read(fd, info.st_size)
        if len(raw) != info.st_size:
            raise ValueError("short read")
        contents[fd] = raw
        return json.loads(raw.decode(), parse_constant=int, object_pairs_hook=waiter._strict)

    def read(name):
        # prefix has checked that the member name is one path component.
        member, folder = hold(name, runs, os.O_DIRECTORY)
        return snapshot(member, "run.json", root, folder)

    try:
        with ExitStack() as opened:
            runs, root = hold(turn.parent, None, os.O_DIRECTORY)
            trees = snapshot(runs, turn.with_suffix(".green").name, root)["trees"]
            if not isinstance(trees, dict):
                return None
            hint = prefix(tree, turn.name, now, trees, read)
            if hint is None:
                return None
            # A same-size rewrite can leave both timestamps unchanged.
            if any(os.pread(fd, len(raw), 0) != raw for fd, raw in contents.items()):
                return None
            # A pinned descriptor alone would miss a replacement of the file or its directory.
            for parent, name, stamp in reversed(seen):
                if _stamp(os.stat(name, dir_fd=parent, follow_symlinks=False)) != stamp:
                    return None
            return hint
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def prefix(tree, line, now, trees, read):
    """(one-based position, total, original check time) of `tree` in a proper prefix of the
    distinct batch its tested tree's entry in `trees` recorded, every batch entry agreeing on
    that check, while the batch's last member, read once by `read(name)` (a record or None),
    still waits in `line` to deliver exactly that batch on top of what is ahead of it; or None."""
    if not _id(tree):
        return None
    width = len(tree)
    entry = trees.get(tree)
    tested = entry.get("tested") if isinstance(entry, dict) else None
    final = trees.get(tested) if _id(tested, width) else None
    delivery = final.get("delivery") if isinstance(final, dict) else None
    if not isinstance(delivery, dict):
        return None
    members, batch = delivery.get("members"), delivery.get("trees")
    if not (type(members) is list and type(batch) is list
            and all(map(_run, members)) and all(_id(each, width) for each in batch)
            and len(members) == len(set(members)) == len(batch) == len(set(batch))
            and tree in batch[:-1] and batch[-1] == tested):
        return None
    entries = [trees.get(each) for each in batch]
    at, leader, checks, code = (final.get(key) for key in _FIELDS[:4])
    # A conflicted leader checked the batch from outside it, so it need not be a member.  JSON
    # true equals 1, so each entry's own time must be a number.
    if not (all(isinstance(each, dict) and each.keys() >= set(_FIELDS)
                and [each[key] for key in _FIELDS] == [final[key] for key in _FIELDS]
                and _time(each["at"]) for each in entries)
            and not any("delivery" in each for each in entries[:-1])
            and _time(now) and 0 <= now - at < land.KEEP and _run(leader)
            and type(checks) is list and checks and all(
                type(command) is str and command.strip() and "\0" not in command
                for command in checks)
            and _id(code)):
        return None
    state = read(members[-1])
    wait = state.get("waiting_on") if isinstance(state, dict) else None
    after = wait.get("after") if isinstance(wait, dict) else None
    # Waiting is asked first, so `land.member` judges no process; a stopped run waits no more.
    if (isinstance(after, dict) and state.get("state") == "waiting" and land.member(state)
            and land.green_delivery(wait) and state.get("run_id") == members[-1]
            and wait["line"] == line and wait["land"] == tested == wait.get("tested", tested)
            and all(_run(name) and name != members[-1] and _id(each, width)
                    for name, each in after.items())
            and list(after.items())[1 - len(batch):] == list(zip(members, batch))[:-1]):
        return batch.index(tree) + 1, len(batch), at
    return None
