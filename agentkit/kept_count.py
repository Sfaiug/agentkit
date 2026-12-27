"""The hourly count behind `config · your runs`: its file, JSON form, age and lock, and beside
it a file of what launches took at each value of a setting (`same_work.counted`).
The tick keeps it detached at low priority (`schedule`, `refresh`); pages only read it (`read`),
counting once themselves (`build`) when none can be read."""

from contextlib import suppress
from fractions import Fraction
import fcntl, json, math, os, subprocess, sys, tempfile, time

from . import config, ledger, owner, rates

FILE, SAME_WORK, LOCK = "your-runs.json", "same-work.json", "your-runs.lock"
AGE, VERSION, NICE, _UNSET = 3600, 1, 19, object()
path, lock_path = lambda: config.STATE / FILE, lambda: config.STATE / LOCK
_stat = lambda info: (info.st_ino, info.st_mtime_ns, info.st_size)
_finite = lambda v: type(v) in (int, float) and math.isfinite(v)
_fresh = lambda at, now: _finite(at) and now - AGE < at <= now
_num = lambda v: None if v is None else round(float(v), 9)
_frac = lambda v: Fraction(v if type(v) is int else str(v) if _finite(v) else "x")


def _unpack(raw):
    if not (isinstance(raw, dict) and type(raw.get("version")) is int
            and raw["version"] == VERSION and _finite(raw.get("at"))):
        return None
    def usage(pts, unr):
        used = rates.Usage()
        used.points.update({(p, pl, m): _frac(v) for p, pl, m, v in pts})
        used.unrated.update({m: _frac(v) for m, v in unr})
        return used
    try:
        plans, r_teams, r_worked = raw["plans"], raw["teams"], raw["worked"]
        if not (isinstance(plans, dict) and isinstance(r_teams, list) and isinstance(r_worked, list)
                and all(isinstance(p, str) and isinstance(f, list) and all(isinstance(n, str) for n in f) for p, f in plans.items())):
            return None
        teams = [{**{r: t[r] for r in ledger.ROLES}, **{k: t[k] for k in ledger.OWN_COUNTS},
                  "hours": {p: None if t["hours"][p] is None else _frac(t["hours"][p]) for p in ledger.HOURS},
                  "usage": {r: usage(*t["usage"][r]) for r in ledger.ROLES}, "usage_own": {r: usage(*t["usage_own"][r]) for r in ledger.ROLES},
                  "outcomes": {(s, ln): (w, bool(lv)) for s, ln, w, lv in t["outcomes"]}} for t in r_teams
                 if all(t[r] is None or isinstance(t[r], dict) for r in ledger.ROLES) and all(type(t[k]) is int for k in ledger.OWN_COUNTS)]
        worked = {(n, e, h, m): (secs, gaps) for n, e, h, m, secs, gaps in r_worked
                  if isinstance(secs, list) and isinstance(gaps, list) and all(_finite(s) for s in secs)}
        return (raw["at"], (plans, teams, worked)) if len(teams) == len(r_teams) and len(worked) == len(r_worked) else None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def read(since=_UNSET, *, with_at=False):
    """`((plans, own_teams, worked), stamp)` when readable and changed since `since`, else `(None, stamp)`."""
    info = None
    try:
        if since is not _UNSET and (cur := _stat(os.stat(path()))) == since:
            return None, cur
        with open(path(), "rb") as file:
            info = _stat(os.fstat(file.fileno()))
            got = None if since is not _UNSET and info == since else _unpack(json.loads(file.read()))
    except (OSError, ValueError, RecursionError):
        return None, info
    return (None if got is None else got if with_at else got[1]), info


def write(plans, own_teams, worked, at=None):
    """Write the kept count atomically as plain JSON; returns its stat stamp."""
    u = lambda d: [[[p, pl, m, _num(v)] for (p, pl, m), v in d.points.items()], [[m, _num(v)] for m, v in d.unrated.items()]]
    body = {"version": VERSION, "at": time.time() if at is None else at, "plans": {p: list(f) for p, f in (plans or {}).items()},
            "teams": [{**{r: t[r] for r in ledger.ROLES}, **{k: t[k] for k in ledger.OWN_COUNTS},
                       "hours": {p: _num(t["hours"][p]) for p in ledger.HOURS},
                       "usage": {r: u(t["usage"][r]) for r in ledger.ROLES}, "usage_own": {r: u(t["usage_own"][r]) for r in ledger.ROLES},
                       "outcomes": [[s, ln, w, bool(lv)] for (s, ln), (w, lv) in t["outcomes"].items()]} for t in own_teams],
            "worked": [[*k, [_num(s) if _finite(s) else -1 for s in secs],
                        [g if ledger._whole(g) else None for g in gaps]] for k, (secs, gaps) in worked.items()]}
    return _put(path(), body)


def write_same_work(teams):
    teams = [{**t, "at": [[*key, [[k, _num(v)] for k, v in sums.items()]] for key, sums in t["at"].items()]} for t in teams]
    _put(config.STATE / SAME_WORK, {"version": VERSION, "teams": teams})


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
    from . import matrix, same_work
    got = matrix.counted(cfg, with_own=True) if until is None else matrix.counted(cfg, until=until, with_own=True)
    res = {p: list(f) for p, f in (got[1] or {}).items()}, got[3], got[4]
    with suppress(OSError) if quiet else suppress():
        stamp = write(*res, at=time.time() if until is None else until)
        if not quiet:
            write_same_work(same_work.counted(got[5]))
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
