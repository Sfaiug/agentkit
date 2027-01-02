"""The hourly count behind `config · your runs` and `· machines`: its file, JSON form, age and
lock, and beside it a file of what launches took at each value of a setting (`same_work.counted`).
The tick keeps it detached at low priority (`schedule`, `refresh`); pages only read it (`read`),
counting once themselves (`build`) when none can be read."""

from collections import Counter, defaultdict
from contextlib import suppress
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
import fcntl, gc, json, os, subprocess, sys, tempfile, threading, time

from . import config, history, ledger, owner, parsed, rates

FILE, SAME_WORK, LOCK = "your-runs.json", "same-work.json", "your-runs.lock"
AGE, VERSION, NICE, _UNSET = 3600, 7, 19, object()
HOURS = ("build", "review")
MOST = 10 ** 18         # more than runs take of anything: a larger number is no count
path, lock_path = lambda: config.STATE / FILE, lambda: config.STATE / LOCK
_stat = lambda info: (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
_finite = lambda v: type(v) in (int, float) and abs(v) <= sys.float_info.max
_fresh = lambda at, now: _finite(at) and now - AGE < at <= now
_num = lambda v: None if v is None else round(float(v), 9)
# Exact, as text, for `Fraction` to read: parts rounded here could sum to another tenth or cent.
_text = lambda v: None if v is None else str(Fraction(v))
_tests = lambda file: {name: took for name, took in json.loads(file.read_bytes()).get(
    "tests", {}).items() if _finite(took) and took >= 0}


def _unpack(raw):
    if not (isinstance(raw, dict) and type(raw.get("version")) is int
            and raw["version"] == VERSION and _finite(raw.get("at"))):
        return None
    def usage(pts, val, unr, secs):
        used = rates.Usage()
        used.points.update({(p, pl, m): Fraction(v) for p, pl, m, v in pts})
        used.valued.update({m: Fraction(v) for m, v in val})
        used.unrated.update({m: Fraction(v) for m, v in unr})
        used.seconds.update({(h, m): Fraction(v) for h, m, v in secs})
        return used
    def role_ok(did, role):
        return did is None or (
            isinstance(did, dict) and "name" in did and "effort" in did
            and (role != "reviewer" or isinstance(did.get("reviewed"), bool))
            and all(did.get(k) is None or isinstance(did.get(k), str)
                    for k in ("name", "effort", "harness", "model", "given")))
    try:
        plans, r_teams, r_worked = raw["plans"], raw["teams"], raw["worked"]
        if not (isinstance(plans, dict) and isinstance(r_teams, list) and isinstance(r_worked, list)
                and all(isinstance(p, str) and isinstance(f, list) and all(isinstance(n, str) for n in f) for p, f in plans.items())):
            return None
        teams = [{**{r: t[r] for r in ledger.ROLES}, **{k: t[k] for k in ledger.OWN_COUNTS},
                  "hours": {p: None if t["hours"][p] is None else Fraction(t["hours"][p]) for p in HOURS},
                  "usage": {r: usage(*t["usage"][r]) for r in ledger.ROLES}} for t in r_teams
                 if all(role_ok(t[r], r) for r in ledger.ROLES) and all(type(t[k]) is int for k in ledger.OWN_COUNTS)]
        worked = {(n, e, h, m): gaps for n, e, h, m, gaps in r_worked if isinstance(gaps, list)}
        return (raw["at"], (plans, teams, worked)) if len(teams) == len(r_teams) and len(worked) == len(r_worked) else None
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
        return None


def _counted(file):
    with suppress(ValueError, RecursionError):
        return _unpack(json.loads(Path(file).read_bytes()))


_HELD, _BEHIND, _READING = {}, {}, defaultdict(threading.Lock)     # by (file, parse)


def _held(*key):
    """`(stamp, parse(file))`, made once a count for every thread, one that asks meanwhile waiting
    for it; None for what cannot be read.  Unlike `parsed`, one just written is kept too: `_put`
    replaces the file whole."""
    file, parse = key
    with _READING[key]:
        stamp = _stat(os.stat(file))
        if key not in _HELD or _HELD[key][0] != stamp:
            try:
                made = parse(file)
            except Exception:
                made = None     # until the file changes: tried at every draw, it would never rest
            _HELD[key] = stamp, made
        return _HELD[key]


def _at_hand(*key):
    """`_held` for who draws: as last read, at once, `(None, None)` before that, and a file changed
    since is read behind it (`reading`)."""
    had = _HELD.get(key, (None, None))
    if _stat(os.stat(key[0])) != had[0] and not (key in _BEHIND and _BEHIND[key].is_alive()):
        def behind():
            with suppress(OSError):     # gone since
                _held(*key)
        thread = threading.Thread(target=behind, daemon=True)
        with suppress(RuntimeError):    # no thread to be had: the next draw asks again
            thread.start()
            _BEHIND[key] = thread
    return had


def reading():
    """Whether a count is being read behind a page, which then draws again once it is not."""
    return any(thread.is_alive() for thread in [*_BEHIND.values()])


def read(since=_UNSET, *, with_at=False, wait=True):
    """`((plans, own_teams, worked), stamp)` when readable and changed since `since`, else
    `(None, stamp)`; not `wait`, as last read (`_at_hand`).  Kept (`_held`), so whoever is given
    it changes nothing in it."""
    try:
        if _stat(os.stat(path())) == since:
            return None, since
        stamp, got = (_held if wait else _at_hand)(path(), _counted)
    except OSError:
        return None, None
    if stamp == since:
        return None, stamp
    return got and (got if with_at else got[1]), stamp


def _before(file):
    with suppress(ValueError, TypeError, LookupError, AttributeError, RecursionError):
        kept = json.loads(Path(file).read_bytes())["before"]
        took = [weeks for logins in kept.values() for weeks in logins.values()]
        if all(type(weeks) is list and len(weeks) == 4 and all(
                points is None or type(points) in (int, float) and 0 <= points <= 100
                for points in weeks) for weeks in took) and any(
                points is not None for weeks in took for points in weeks):
            return kept
    return {}


def used_before():
    """`week_meters.before` of the last count, read once a count, {} where none can be read."""
    with suppress(OSError):
        return parsed.read(path(), _before)
    return {}


def tests():
    """What a test takes on each machine, in seconds, by the name its checks record, of the day
    before the count (history.test_lengths); none where the count holds none or cannot be read."""
    with suppress(OSError, ValueError, RecursionError, AttributeError):
        return parsed.read(path(), _tests)
    return {}


def write(plans, own_teams, worked, at=None, before=None, tests=None):
    """Write the kept count atomically as plain JSON, `before` as used_before() and `tests` as
    tests() read them: its stamp."""
    u = lambda d: [[[p, pl, m, _text(v)] for (p, pl, m), v in d.points.items()],
                   *([[m, _text(v)] for m, v in part.items()] for part in (d.valued, d.unrated)),
                   [[*ran, _text(v)] for ran, v in d.seconds.items()]]
    body = {"version": VERSION, "at": time.time() if at is None else at, "before": before or {}, "plans": {p: list(f) for p, f in (plans or {}).items()},
            "teams": [{**{r: t[r] for r in ledger.ROLES}, **{k: t[k] for k in ledger.OWN_COUNTS},
                       "hours": {p: _text(t["hours"][p]) for p in HOURS},
                       "usage": {r: u(t["usage"][r]) for r in ledger.ROLES}} for t in own_teams],
            "worked": [[*k, [g if ledger._whole(g) else None for g in gaps]]
                       for k, gaps in worked.items()], "tests": tests or {}}
    return _put(path(), body)


def write_same_work(teams, at_once):
    teams = [{**t, "at": [[*key, [[k, _num(v)] for k, v in sums.items()]] for key, sums in t["at"].items()]} for t in teams]
    _put(config.STATE / SAME_WORK, {"version": VERSION, "teams": teams, "at_once": _num(at_once)})


def same_work():
    """`(teams, at_once)` as `same_work.counted` wrote them, as last read (`_at_hand`), else None."""
    try:
        return _at_hand(config.STATE / SAME_WORK, _same_work)[1]
    except OSError:
        return None


def _same_work(path):
    def amount(n):
        if type(n) not in (int, Decimal) or not -MOST < n < MOST:
            raise ValueError
        return round(n, 9)      # as `_num` wrote it: a Fraction of 1e-999999999 would never end

    swept = gc.isenabled()
    gc.disable()        # half the time here went into a search for garbage in what was just read
    try:
        with suppress(KeyError, TypeError, ValueError, AttributeError, ArithmeticError,
                      RecursionError):
            raw = json.loads(path.read_bytes(), parse_float=Decimal)
            at_once = Fraction(amount(raw["at_once"]))
            teams = [{**{role: team[role] and dict(team[role]) for role in ledger.ROLES}, "at": {
                (setting, value): Counter({tuple(key) if type(key) is list else key: amount(took)
                                           for key, took in sums})
                for setting, value, sums in team["at"]}} for team in raw["teams"]]
            if raw["version"] == VERSION and at_once > 0 and all(
                    type(value) is int for team in teams for _, value in team["at"]):
                return teams, at_once
    finally:
        if swept:
            gc.enable()


def _put(dest, body):
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(json.dumps(body, separators=(",", ":"), allow_nan=False).encode())
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, dest)
        return _stat(os.stat(dest))
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise


def due(now=None, *, locked=False):
    """Whether the tick should refresh: missing, unreadable or an hour old, not running or failed < 1h ago."""
    now = time.time() if now is None else now
    got, _ = read(with_at=True)
    if got and _fresh(got[0], now):
        return False
    try:
        with open(lock_path(), "rb") as file:
            if not locked:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            ver, at = file.read().decode().split()
            return not (int(ver) == VERSION and _fresh(float(at), now))
    except BlockingIOError:
        return False
    except (OSError, ValueError):
        return True


def build(cfg, *, until=None, quiet=True):
    """Count the last 30 days and write it (`quiet`: no write errors, no same work): `(got, stamp)`."""
    from . import matrix, same_work, week_meters
    got = matrix.counted(cfg, with_own=True) if until is None else matrix.counted(cfg, until=until, with_own=True)
    res = {p: list(f) for p, f in (got[1] or {}).items()}, got[3], got[4]
    at = time.time() if until is None else until
    took = history.test_lengths(at - 86400, at)
    with suppress(OSError) if quiet else suppress():
        stamp = write(*res, at=at, before=week_meters.before(cfg, at), tests=took)
        if not quiet:
            write_same_work(*same_work.counted(got[5]))
        return res, stamp
    return res, None


def refresh(cfg=None, *, now=None):
    """Under the lock, count and write if due; on failure keep the last count and wait an hour."""
    config.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        at = time.time() if now is None else now
        if not due(at, locked=True):
            return False
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"{VERSION} {at}\n".encode(), 0)   # stamp before counting: failure waits an hour
        build(config.load() if cfg is None else cfg, until=now, quiet=False)
        os.ftruncate(fd, 0)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


def schedule(log):
    """Start a detached low-priority count when due and none is running."""
    if not due():
        return
    try:
        subprocess.Popen([sys.executable, "-m", "agentkit.kept_count"], cwd=config.REPO, env=owner.unmarked(config.child_env()),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        log(f"WARN could not start kept count: {exc}")


if __name__ == "__main__":
    owner.mark("kept count")
    with suppress(OSError):
        os.nice(NICE)
    refresh()
