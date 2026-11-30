"""Askings for a name to be passed over sooner: a hint, and no more.

This module hides how an asking is kept: an empty file by that name in a directory of its own
under ak's state.  An asking decides nothing itself -- whatever takes it decides from what that
name holds, never from the asking, so a miss, a second pass or a stale name is never wrong.
"""

import os
import stat
from pathlib import Path

from . import config


def _folder():
    return config.STATE / "seat-pass"


def ask(name):
    """Record an asking for `name`.  An asking is only a hint, so an unavailable path never
    stops its caller."""
    if (not isinstance(name, str) or not name or "\x00" in name
            or Path(name).name != name or name in (".", "..")):
        return
    folder = _folder()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        os.close(os.open(folder / name, os.O_CREAT | os.O_WRONLY, 0o600))
    except OSError:
        pass


def standing():
    """Whether an asking `take` would take stands, removing none."""
    folder = _folder()
    try:
        info = os.stat(folder)
        if not os.access(folder, os.W_OK | os.X_OK,
                         effective_ids=os.access in os.supports_effective_ids):
            return False
        euid = os.geteuid()
        sticky = bool(info.st_mode & stat.S_ISVTX) and euid != 0 and info.st_uid != euid
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if not entry.is_dir(follow_symlinks=False) and (
                            not sticky or entry.stat(follow_symlinks=False).st_uid == euid):
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def take():
    """The names asked for, each asking removed before this returns so one made later stands
    for the next `take`."""
    folder = _folder()
    try:
        names = os.listdir(folder)
    except OSError:
        return set()
    taken = set()
    for name in names:
        try:
            (folder / name).unlink()
        except OSError:
            continue
        taken.add(name)
    return taken
