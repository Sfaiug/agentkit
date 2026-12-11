"""What changed in ak's state and config since the last look, cheap enough to ask often.

It hides which file names in STATE, and config.toml in HOME, dirty which part of a screen
(`classify_name`); touching the tmux move marker SEATS_MOVED (`touch_seats_moved`); and how a
`ChangeTracker` notices: four stats -- STATE, its runs' and seats' moved markers, config.toml --
answer an idle poll, and only when one moved does it diff every classified file's stat."""

import contextlib
import os

from . import config, themes

SEATS_MOVED = "seats-moved"    # in STATE, beside config.runs_moved_path()
GONE = (FileNotFoundError, NotADirectoryError)   # nothing there, or a file where a directory was

_NAMED = {SEATS_MOVED: ("tmux", "sessions"), config.runs_moved_path().name: ("runs",),
          "usage.json": ("usage",), "watch.json": ("watch",), themes.KEPT: ("kept",)}
# The seat's own files a row is drawn from, and whether a change of one lists sessions again
_SEAT_KINDS = {"seat": False, "notify": False, "plan": False, "hook": False, "session": True}


def seats_moved_path():
    return config.STATE / SEATS_MOVED


def touch_seats_moved():
    """Mark that seats moved; never raises, as a mark missed only waits for a full poll."""
    with contextlib.suppress(OSError):
        seats_moved_path().parent.mkdir(parents=True, exist_ok=True)
        seats_moved_path().touch()


def empty_change():
    return {"seats": set(), "sessions": False, "runs": False, "usage": False, "config": False,
            "tmux": False, "kept": False, "watch": False, "all": False}


def merge_change(base, extra):
    """`base`, each flag of `extra` OR-ed into it and its seats added; None adds nothing."""
    for key, value in (extra or {}).items():
        base[key] |= value
    return base


def classify_name(name, home=False):
    """The change a file of this name in HOME (`home`) or STATE stands for, a new dict each call;
    None for any other name, a temporary or lock beside one included, or any other type."""
    if not isinstance(name, (str, bytes)) or "\0" in os.fsdecode(name):
        return None             # a Path names a place, not one listed name
    try:
        name = os.fsdecode(os.fsencode(name))     # raises for a str no file name can spell
    except UnicodeError:
        return None
    change, (kind, seat) = empty_change(), config.seat_file_owner(name) or (None, None)
    if home:
        change["config"] = name == config.CONFIG_NAME
    elif name in _NAMED:
        change.update(dict.fromkeys(_NAMED[name], True))
    elif kind in _SEAT_KINDS and name == f"{kind}-{seat}.{config.SEAT_FILES[kind]}":
        change["seats"], change["sessions"] = {seat}, _SEAT_KINDS[kind]
    return change if any(change.values()) else None


def _stat(path):
    try:
        info = os.stat(path)
    except GONE:
        return None             # any other error ends the poll, for the next to read again
    return info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size


def _marks(state_dir=None, home_dir=None):
    state = os.fspath(config.STATE if state_dir is None else state_dir)
    home = os.fspath(config.HOME if home_dir is None else home_dir)
    return [state, os.path.join(state, config.runs_moved_path().name),
            os.path.join(state, SEATS_MOVED), os.path.join(home, config.CONFIG_NAME)]


def quick_stamp(state_dir=None, home_dir=None):
    """The four stats a `ChangeTracker` answers an idle poll with, as one tuple to compare; None
    where one failed, but for nothing there (`_stat`)."""
    try:
        return tuple(_stat(path) for path in _marks(state_dir, home_dir))
    except OSError:
        return None


class ChangeTracker:
    """What changed in `state_dir` (STATE) and `home_dir`'s config.toml (HOME) since its last
    poll.  ak replaces a STATE file whole, which moves STATE's stamp; the markers and config.toml
    change in place too, so each is stamped itself.  A change that moves none of the four -- one
    in place, or one within the grain of the filesystem's clock its stamp was read in -- only a
    `full` poll sees."""

    def __init__(self, state_dir=None, home_dir=None):
        self.marks = _marks(state_dir, home_dir)
        self.state = self.marks[0]
        self.stamp = self.files = None

    def poll(self, full=False):
        """The change since the last poll, merged, or None for none; the first poll's is `all`.
        A stamp that has not moved answers alone, four stats, unless `full`."""
        try:
            stamp = [_stat(path) for path in self.marks]
            if stamp == self.stamp and not full:
                return None
            try:
                names = os.listdir(self.state)
            except GONE:
                names = ()
            files = {(False, name): _stat(os.path.join(self.state, name))
                     for name in names if classify_name(name)}
        except OSError:
            self.stamp = None   # cut short: the next poll reads again
            return None
        files[True, config.CONFIG_NAME], self.stamp = stamp[3], stamp
        change = empty_change()
        change["all"], old, self.files = self.files is None, self.files or {}, files
        for home, name in files.keys() | old.keys():
            if files.get((home, name)) != old.get((home, name)):
                merge_change(change, classify_name(name, home=home))
        return change if any(change.values()) else None
