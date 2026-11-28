"""Askings for a name to be passed over sooner: a hint, and no more.

This module hides how an asking is kept: an empty file by that name in a directory of its own
under ak's state.  An asking decides nothing itself -- whatever takes it decides from what that
name holds, never from the asking, so a miss, a second pass or a stale name is never wrong.
"""

import os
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


def take():
    """The names asked for, each asking removed before this returns so one made later stands
    for the next `take`."""
    folder = _folder()
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return set()
    taken = set()
    for name in names:
        try:
            (folder / name).unlink()
        except (FileNotFoundError, IsADirectoryError):
            continue
        taken.add(name)
    return taken
