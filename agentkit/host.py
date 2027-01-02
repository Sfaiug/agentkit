"""Read-only host and cgroup counters, with no policy and no agentkit import but `pair_clock`,
which loads none either."""

import contextvars
import functools
import json
import locale
import math
import os
import re
import shutil
import stat
import subprocess
import time
import unicodedata
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import NamedTuple

from .pair_clock import boot as boot_id     # `host.boot_id`: the boot the whole of ak sees

PROC = Path("/proc")
OWN_CGROUP = PROC / "self/cgroup"
CGROUP_ROOT = Path("/sys/fs/cgroup")
HOST_DRIVE = Path("/etc/ak-host-drive")     # WSL2's mount of the Windows drive holding its disk
_MIB = 1 << 20
_PINNED_CGROUP = contextvars.ContextVar("ak_pinned_cgroup", default=...)


def cpu_count():
    return os.cpu_count() or 1


def alive(pid):
    """Process existence only; run ownership also requires process_active's identity check."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True
    return True


class ProcStat(NamedTuple):
    """The fields of `/proc/<pid>/stat` ak reads: state letter, parent, start in clock ticks,
    POSIX session."""
    state: str
    ppid: int
    start: int
    session: int

    @property
    def exited(self):
        """A zombie or a dead task: it runs nothing, though it may still answer kill(0)."""
        return self.state in ("Z", "X")


def proc_stat(pid, proc_root=PROC):
    """That process's `ProcStat`, or None where its stat cannot be read.

    The command name sits in parentheses and may hold spaces or `)`, so the fields are
    counted after the last `)`.  Linux keeps 15 bytes of a name, which may end inside a
    UTF-8 character, so we skip the name before decoding.  What None means -- gone,
    hidden, or not proof of anything -- is the caller's to say.
    """
    try:
        fields = _stat_fields(proc_root, str(pid))
        return ProcStat(fields[0], int(fields[1]), int(fields[19]), int(fields[3]))
    except (OSError, ValueError, IndexError):
        return None


def work_ticks(pid, proc_root=PROC):
    """The clock ticks `pid` and each process whose parent it is have used, themselves and in
    the children they have waited for; None where /proc cannot be listed or `pid`'s stat cannot
    be read.  `proc_root` as in `proc_stat`.

    No total, only a reading to compare: two that differ say work was done.  Each child is
    read before `pid`, so a child `pid` waits for between the two reads counts twice rather
    than not at all, and a child gone before its read adds nothing.  What a child has waited
    for is in its own stat, so its children are not read: each read is another chance of a
    process gone or a pid reused, and a parent that starts its workers itself, as rsync its
    receiver and its ssh, needs none.
    """
    root = Path(proc_root)
    try:
        read = [_ticks(root / entry) for entry in os.listdir(root) if entry.isdigit()]
    except OSError:
        return None
    children = sum(ticks for parent, ticks in filter(None, read) if parent == pid)
    own = _ticks(root / str(pid))
    return None if own is None else own[1] + children


def _ticks(process):
    """(parent, ticks used itself and by the children it has waited for) of a process, or None
    where its stat cannot be read."""
    try:
        fields = _stat_fields(process)
        utime, stime, cutime, cstime = map(int, fields[11:15])
        return int(fields[1]), utime + stime + cutime + cstime
    except (OSError, ValueError, IndexError):
        return None


def environ_span(pid):
    """(first, past last) address of that process's start environment in its memory, the bytes
    its /proc environ shows; None where its stat cannot say."""
    try:
        fields = _stat_fields(PROC / str(pid))
        return int(fields[47]), int(fields[48])
    except (OSError, ValueError, IndexError):
        return None


def _stat_fields(process, *parts):
    """The fields of a process's stat after its name, counted after the last `)` (`proc_stat`)."""
    # cpu_room reads this once per thread per look. A file object also stats every one.
    fd = os.open(os.path.join(process, *parts, "stat"), os.O_RDONLY)
    try:
        chunks = []
        while chunk := os.read(fd, 8192):
            chunks.append(chunk)
    finally:
        os.close(fd)
    fields = b"".join(chunks).rsplit(b")", 1)[1]
    return fields.decode(locale.getpreferredencoding(False), errors="replace").split()


def detached():
    """Whether this process leads its own session without a controlling terminal."""
    try:
        fields = _stat_fields(PROC, "self")
        return fields[3] == str(os.getpid()) and fields[4] == "0"  # session, tty_nr
    except (OSError, IndexError):
        return False


def parents():
    """{pid: parent pid} of every process still running, from /proc, or from `ps` where there
    is none (macOS); {} where neither answers."""
    try:
        return {int(entry): stat.ppid for entry in os.listdir(PROC) if entry.isdigit()
                if (stat := proc_stat(entry, PROC)) is not None and not stat.exited}
    except OSError:
        pass
    try:
        rows = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "stat="],
                              capture_output=True, encoding="utf-8", errors="replace").stdout
    except OSError:
        return {}
    return {int(words[0]): int(words[1]) for words in map(str.split, rows.splitlines())
            if len(words) == 3 and words[0].isdigit() and words[1].isdigit()
            and words[2][0] not in "ZX"}


def process_identity(pid):
    """Linux process birth, including the boot so a reboot cannot recycle an identity."""
    stat = proc_stat(pid)
    if stat is None or stat.exited or (boot := boot_id()) is None:
        return None
    try:
        btime = next(line.split()[1] for line in Path("/proc/stat").read_text().splitlines()
                     if line.startswith("btime "))
        return {"boot": boot, "ticks": stat.start,
                "started_at": int(btime) + stat.start / os.sysconf("SC_CLK_TCK")}
    except (OSError, ValueError, StopIteration):
        return None


def process_age(pid, proc_root=PROC):
    """Seconds since that process started, or None where it is gone or a zombie; `proc_root` as
    in `proc_stat`.

    Read on the boot clock its start is counted on: a birth on the wall clock goes through
    btime, which is whole seconds, and makes the process up to a second older than it is."""
    stat = proc_stat(pid, proc_root)
    if stat is None or stat.exited:
        return None
    return time.clock_gettime(time.CLOCK_BOOTTIME) - stat.start / os.sysconf("SC_CLK_TCK")


def _cgroup_text(pid="self", cgroup_file=None):
    if cgroup_file is None:
        cgroup_file = (os.environ.get("AK_CGROUP_FILE") or OWN_CGROUP
                       if pid == "self" else PROC / str(pid) / "cgroup")
    try:
        with Path(cgroup_file).open(newline="") as membership:
            return membership.read()
    except (OSError, ValueError, TypeError):
        return None


def process_cgroup(pid="self", cgroup_file=None):
    """The unified cgroup holding a process, relative to the cgroup root, or None."""
    if pid == "self" and (pinned := _PINNED_CGROUP.get()) is not ... and cgroup_file in (None, pinned[0]):
        return pinned[1]
    return _unified(_cgroup_text(pid, cgroup_file))


def _unified(text):
    return next((row[3:] for row in (text or "").split("\n") if row.startswith("0::")), None)


def _usable_cgroup(relative):
    """Usable unified cgroup path (root-relative, no NUL, `.` or `..`), or None."""
    if not relative or not relative.startswith("/") or "\0" in relative:
        return None
    parts = () if relative == "/" else relative[1:].split("/")
    return None if any(part in ("", ".", "..") for part in parts) else relative


@contextmanager
def pinned_cgroup(cgroup_file=None):
    """Keep this process's membership, even if unknown, for the duration of one decision."""
    relative = _usable_cgroup(process_cgroup(cgroup_file=cgroup_file))
    token = _PINNED_CGROUP.set((cgroup_file, relative))
    try:
        yield relative
    finally:
        _PINNED_CGROUP.reset(token)


def cgroup_contains(name, pid="self"):
    """Whether the process's membership names this group, including legacy hierarchies."""
    return name in (_cgroup_text(pid) or "")


def user_manager_holds():
    """Whether this user's systemd manager holds this process: its membership lies under
    `user@<uid>.service`.  One whose membership cannot be read is held by none."""
    return _manager_holds((_cgroup_text() or "").split("\n"))


def _manager_holds(rows):
    # A whole component: a system unit `backup-user@<uid>.service` only ends like the manager's.
    unit = f"user@{os.getuid()}.service"
    return any(unit in row.split("/") for row in rows)


def cgroup_path(relative="", cgroup_root=None):
    root = cgroup_root if cgroup_root is not None else os.environ.get("AK_CGROUP_ROOT", CGROUP_ROOT)
    return Path(root) / relative.lstrip("/")


def cgroup_pids(relative, *, complete=False):
    """The pids, in order, the kernel holds in that cgroup and every one under it: a group's own
    `cgroup.procs` leaves out its children's.  A list or directory that cannot be read adds none,
    or, with `complete`, makes the answer None, since it may hide any process; a threaded
    child's list never can be read, and its processes are on its thread root's."""
    pids, unread = [], []
    for directory, _, _ in os.walk(cgroup_path(relative), onerror=unread.append):
        try:
            pids += [int(pid) for pid in (Path(directory) / "cgroup.procs").read_text().split()]
        except (OSError, ValueError) as error:
            unread.append(error)
    return None if complete and unread else sorted(pids)


def memory_mb(name, meminfo=None, *, whole=False):
    """One host memory counter in MiB, or None when missing or unreadable."""
    path = Path(meminfo) if meminfo else PROC / "meminfo"
    try:
        for line in path.read_text().splitlines():
            if line.startswith(f"{name}:"):
                value = line.split()[1]
                return int(value) // 1024 if whole else float(value) / 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _mem_total_mb(meminfo=None):
    return memory_mb("MemTotal", meminfo, whole=True)


def cgroup_tasks(cgroup):
    """(tasks running, ceiling), with None for each missing or unreadable counter."""
    numbers = []
    for name in ("pids.current", "pids.max"):
        try:
            value = (cgroup / name).read_text().strip()
        except OSError:
            value = ""
        numbers.append(int(value) if value.isdigit() else None)
    return tuple(numbers)


def children_tasks(cgroup, leaving_out):
    """The tasks each directory under a cgroup but one holds now, added up.

    Its first level alone: a cgroup's count already counts what is under it.  A `pids.current`
    missing or unreadable counts as 0, as in a cgroup without the pids controller.
    """
    return sum(int(_read_number(tasks) or 0) for tasks in Path(cgroup).glob("*/pids.current")
               if tasks.parent != leaving_out)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def _usable_mb(value):
    """Whether `value` is a finite non-negative reading in MiB."""
    return (value := _number(value)) is not None and value >= 0


def _reading(readings, *names):
    for name in names:
        value = _number(readings.get(name))
        if value is not None:
            return value
    return None


def _g(value):
    if value is None:
        return "?"
    value = value / 1024
    return f"{value:.1f}".rstrip("0").rstrip(".")


def resident_bytes(pid, proc_root=PROC):
    """Resident bytes for one pid from its statm, or None where unread."""
    try:
        resident = int((Path(proc_root) / str(pid) / "statm").read_text().split()[1])
    except (OSError, ValueError, IndexError):
        return None
    try:
        return resident * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        return None


def _unit_memory(readings, *, require_used=True):
    """(used, high, raw, name, swap) for the nearest limited unit, or None.

    Skips non-finite and negative ceilings and use. Admission requires measured use;
    checks pass `require_used=False` to keep a ceiling even without use.
    Only raw includes reclaimable file cache. Neither figure includes swap.
    """
    def available(used, high):
        return _usable_mb(high) and (not require_used or _usable_mb(used))

    limits = readings.get("unit_limits")
    if isinstance(limits, (tuple, list)):
        for entry in limits:
            if not isinstance(entry, (tuple, list)) or len(entry) < 2:
                continue
            used, high = entry[0], entry[1]
            if not available(used, high):
                continue
            raw = entry[2] if len(entry) > 2 and _usable_mb(entry[2]) else None
            name = entry[3] if len(entry) > 3 and isinstance(entry[3], str) and entry[3] else None
            swap = (entry[4] or 0.0) if len(entry) > 4 and _usable_mb(entry[4]) else 0.0
            return (used if _usable_mb(used) else None, high, raw, name, swap)

    def read(*names):
        return next((value for name in names if _usable_mb(value := readings.get(name))), None)

    current = read("unit_memory_current_mb", "memory_current_mb")
    high = read("unit_memory_high_mb", "memory_high_mb")
    if available(current, high):
        raw = read("unit_memory_raw_mb", "unit_memory_with_cache_mb", "memory_raw_mb")
        name = readings.get("unit_memory_name", readings.get("unit_name"))
        name = name if isinstance(name, str) and name else None
        return (current, high, raw, name, read("unit_memory_swap_mb") or 0.0)
    return None


def _slice_or_unit_memory(readings):
    """(used, high, raw, name, swap) for the slice, else the nearest limited unit."""
    used = _reading(readings, "slice_memory_used_mb")
    high = _reading(readings, "slice_memory_high_mb")
    if _usable_mb(used) and _usable_mb(high):
        swap = _reading(readings, "slice_memory_swap_mb")
        return (used, high, None, None, (swap or 0.0) if _usable_mb(swap) else 0.0)
    return _unit_memory(readings)


def _read_number(path, *, bytes_to_mb=False, unread=None):
    """The number in `path`, None for `max` or no such file, `unread` where it cannot be read."""
    try:
        value = path.read_text().strip()
    except FileNotFoundError:
        return None
    except OSError:
        return unread
    if value == "max":
        return None
    try:
        value = float(value)
    except ValueError:
        return unread
    return value / (1024 * 1024) if bytes_to_mb else value


def _swap_mb(cgroup, *, missing=0.0):
    """A cgroup's memory in swap in MB. An early wake needs to distinguish an unread counter
    (`missing=None`) from a measured zero. Ordinary readings charge zero for either.

    Named beside RAM, never added to it: a cap bounds RAM alone, the kernel moves cold pages
    to swap to make room, and what paging them back costs shows as memory pressure, which the
    gate reads over a minute.  Counted as RAM, seats' cold swap kept every run out of a calm
    slice for a day (25 Oct 2026); only the runs slice's swap past `swap_allowance_mb` takes a
    run's room.
    """
    value = _read_number(Path(cgroup) / "memory.swap.current", bytes_to_mb=True)
    return missing if value is None else value


def swap_allowance_mb(cap_mb):
    """The swap a job, or a slice, capped at `cap_mb` of RAM holds before it is one too many:
    a quarter of its cap (`run.run_scope_limits` says why)."""
    return cap_mb // 4


def _reclaimable_mb(path):
    """Reclaimable file cache in MB from a cgroup's memory.stat, or None.

    The kernel reclaims file cache under pressure, before any OOM kill: the pages on its
    file lists, active_file and inactive_file. tmpfs and shared memory sit on the anon
    lists, which no reclaim frees without swap, and locked or ramfs pages on the
    unevictable one, so `file`, which counts them all, would overstate it.
    """
    try:
        text = path.read_text()
    except OSError:
        return None
    values = []
    for line in text.splitlines():
        key, _, rest = line.partition(" ")
        if key in ("active_file", "inactive_file"):
            try:
                values.append(float(rest.split()[0]))
            except (ValueError, IndexError):
                continue
    return sum(values) / (1024 * 1024) if values else None


def _unit_memory_limits(cgroup_file=None, cgroup_root=None, *, all_limits=False, hard=False):
    """The nearest ancestor with a finite memory.high, as one (used, high, raw, name, swap).

    The used figure excludes reclaimable file cache; neither it nor raw includes swap. An empty
    list means no finite limit or no reading of its use. With `all_limits`, include each
    enclosing limit, memory.max too: a child cannot spend its parent's headroom.
    With `hard`, read only enclosing memory.max caps; reclaim frees file cache before an
    OOM kill there too, and where memory.stat cannot say how much, all of it counts.
    """
    try:
        relative = next(line.split("::", 1)[1] for line in
                        (_cgroup_text(cgroup_file=cgroup_file) or "").splitlines()
                        if "::" in line)
    except (OSError, StopIteration, IndexError):
        return []
    root = cgroup_path(cgroup_root=cgroup_root)
    current = root / relative.lstrip("/")
    limits = []
    while current == root or root in current.parents:
        high = _read_number(current / ("memory.max" if hard else "memory.high"),
                            bytes_to_mb=True)
        if all_limits and not hard:
            cap = _read_number(current / "memory.max", bytes_to_mb=True)
            if cap is not None:
                high = min(high, cap) if high is not None else cap
        if high is not None:
            raw = _read_number(current / "memory.current", bytes_to_mb=True)
            cache = _reclaimable_mb(current / "memory.stat")
            if cache is None and hard:
                cache = 0.0
            if raw is not None and cache is not None:
                swap = _swap_mb(current)
                limits.append((max(0.0, raw - cache), high, raw,
                               current.name if current != root else "/", swap))
            if not (all_limits or hard):
                return limits
        if current == root:
            break
        current = current.parent
    return limits


class _Planned:
    """`units` for a run not started yet: they name none of a live run's units."""

    def __contains__(self, _):
        return False


# A shared read's `units` for a run not started yet (`_start`): in a new unit directly in the
# runs slice where `_chain` reaches it, else here; or here, in this process's cgroup, beside one.
PLANNED_RUN, PLANNED_HERE = _Planned(), _Planned()


def _chain(root, group):
    """Each group from `root` down to `group` opened through no link, as (identity, pids.max), or
    None where one is missing or a link, or `group` lies outside `root`, through `..` too.

    The ceiling is kept with the identity: a group made again can take its old inode number."""
    try:
        parts = group.relative_to(root).parts
    except (AttributeError, ValueError):
        return None
    chain = [] if ".." in parts else [(_cpu_identity(None, fd), _task_count(fd, "pids.max"))
                                      for _, fd, _ in _cpu_path(root, parts)]
    return chain if len(chain) == len(parts) + 1 else None


def _start(relative, cgroup_root, runs, run_units):
    """The common start for a planned run's memory and tasks and its initial `_chain`."""
    if not relative or run_units not in (PLANNED_RUN, PLANNED_HERE):
        return None, None
    root = cgroup_path("", cgroup_root)
    if run_units is PLANNED_RUN and (chain := _chain(root, runs and Path(runs))):
        return Path(runs), chain
    return (own := cgroup_path(relative, root)), _chain(root, own)


def _memory_limits(group):
    """The group's memory.high and memory.max in MB, None for one not set, `math.nan` for one
    unread: no usable limit to a reader of room, yet not surely none."""
    return [_read_number(group / f"memory.{n}", bytes_to_mb=True, unread=math.nan) for n in ("high", "max")]


def _memory_groups(cgroup_file=None, cgroup_root=None, *, runs=None, run_units=(), planned=None,
                   slice_dir=None):
    """Each memory.high and memory.max around this process, or around the runs slice `runs` for one
    in its own scope there, one of `run_units`, or around where a run is `planned` to start
    (`_start`), as (group, free, ceiling) in MB; those whose use is read as (holds no `runs`, is a
    memory.max, group, `unit_limits` entry), sorted; the start, slice pressure and runs' swap.

    Free is None where use is unread, including under a ceiling that changed during a planned
    read, and so is an unread ceiling. A group gone or made again loses its whole sample. File cache counts as used where
    memory.stat cannot say how much reclaim frees, as under a cap (`_unit_memory_limits`).
    """
    relative = _usable_cgroup(process_cgroup(cgroup_file=cgroup_file))
    if not relative:
        return None, [], None, None, None
    root, own = cgroup_path(cgroup_root=cgroup_root), cgroup_path(relative, cgroup_root)
    start = planned or (runs if own.parent == runs and own.name in run_units else own)
    groups, units = [], []
    pressure = runs_swap = None

    for group in (start, *start.parents):
        if not group.is_relative_to(root):
            break
        for fd in _direct_group(group, root) if planned else (None,):
            here = Path("/proc/self/fd", str(fd)) if planned else group
            high, cap = _memory_limits(here)
            groups += [(str(group), None, None) for limit in (high, cap) if limit is math.nan]
            limited = _usable_mb(high) or _usable_mb(cap)
            if not limited and not (planned and group in (runs, slice_dir)):
                continue    # even uncapped, the runs' swap and slice pressure can hold a launch
            raw = charged_mb(here) if limited else None
            cache = _reclaimable_mb(here / "memory.stat") if limited else None
            stalls = _slice_pressure(here, "memory") if planned and group == slice_dir else None
            swap = _swap_mb(here) if limited or group == runs else None
            again = _memory_limits(here) if planned and limited else (high, cap)
            if planned and _cpu_identity(group) != _cpu_identity(None, fd):
                raw = swap = stalls = None
            if group == runs:
                runs_swap = swap
            if group == slice_dir:
                pressure = stalls
            used = None if raw is None else max(0.0, raw - (cache or 0.0))
            read = [(ceiling, used if ceiling == now else None)
                    for ceiling, now in zip((high, cap), again) if _usable_mb(ceiling)]
            groups += [(str(group), None if used is None else ceiling - used, ceiling)
                       for ceiling, used in read]
            held = (runs or start).is_relative_to(group)
            units += [(not held, ceiling != high, group, (used, ceiling, raw, group.name, swap))
                      for ceiling, used in read if used is not None]
    return groups, sorted(units, key=lambda unit: unit[:2]), start, pressure, runs_swap


def _pressure_avg(text):
    """The larger `some` percentage of avg10 and avg60 in a pressure body, or None when it
    says none: two calm ten-second readings must not hide a minute of stalls."""
    for line in text.splitlines():
        if line.startswith("some "):
            try:
                return max(float(part.split("=", 1)[1]) for part in line.split()
                           if part.startswith(("avg10=", "avg60=")))
            except ValueError:
                return None
    return None


def _slice_pressure(slice_dir, resource):
    """The cgroup's `some` stalls for a resource (`_pressure_avg`), or None where nothing answers."""
    if slice_dir is None:
        return None
    return _pressure_avg(_read_counter(slice_dir / f"{resource}.pressure") or "")


def _pressure_total(path, *, stamped=None):
    """Cumulative `some` CPU stall microseconds from a PSI file, or None where unread."""
    total = None
    try:
        for line in (_stamp(_read_counter(path), stamped) or "").splitlines():
            if line.startswith("some "):
                for field in line.split():
                    if field.startswith("total="):
                        total = int(field.split("=", 1)[1])
                        if not 0 <= total < 2 ** 64:
                            return None     # Linux PSI totals are u64; reject malformed counters
    except ValueError:
        return None
    return total


def _cpu_pressure(paths, delay):
    """Current CPU stall percentage over a measured window, across the named groups.

    PSI's cumulative `some total` catches contention now, including short bursts
    the ten-second average dilutes. Missing or reset counters are no reading.
    """
    return _sample_cpu(pressure_paths=paths, delay=delay)[1]


def _slice_cpu_stat(slice_dir, priority=False):
    """The cgroup's cpu.stat counters as {name: value}, or None where nothing answers.

    Counters are cumulative since the cgroup was created.
    """
    if slice_dir is None:
        return None
    try:
        text, _ = _group_text(slice_dir / "cpu.stat", priority)
        if text is None:
            return None
    except OSError:
        return None
    counters = {}
    for line in text.splitlines():
        key, _, rest = line.partition(" ")
        if not key:
            continue
        try:
            counters[key] = int(rest.split()[0])
        except (ValueError, IndexError):
            continue
    return counters


def _parse_cpu_max(text, *, direct=False):
    """Finite positive CPU quota in cores from `cpu.max` text, or None (`max` sets none)."""
    if direct and text:
        text = " ".join(text.split())
    match = re.fullmatch(r"([0-9]+) ([0-9]+)\n?", text) if text else None
    if not match:
        return None
    try:
        allow, period = int(match[1]), int(match[2])
        cores = allow / period if allow > 0 and period > 0 else 0.0
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    return cores if math.isfinite(cores) and cores > 0 else None


def _parse_cpuset_effective(text, ranges=None):
    """CPU count from ascending ASCII decimal ranges in `cpuset.cpus.effective`, or None."""
    body = text[:-1] if text and text.endswith("\n") else (text or "")
    if not body or not body.isascii():
        return None
    total, prev = 0, -1
    try:
        for item in body.split(","):
            bounds = item.split("-")
            if len(bounds) not in (1, 2) or not all(part.isdigit() for part in bounds):
                return None
            start, end = int(bounds[0]), int(bounds[-1])
            if start <= prev or end < start:
                return None
            if ranges is not None:
                ranges.append(range(start, end + 1))
            total, prev = total + end - start + 1, end
    except ValueError:
        return None
    return total


def _read_regular(name, dir_fd, flags, encoding, limit=-1):
    """Open without waiting for a FIFO writer, then check the descriptor; None past `limit`."""
    fd = -1
    try:
        fd = os.open(name, os.O_RDONLY | flags | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0),
                     dir_fd=dir_fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "r", encoding=encoding, newline="") as file:
            fd = -1
            text = file.read(limit + 1 if limit >= 0 else -1)
            return None if 0 <= limit < len(text) else text
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def _read_cgroup_file(dir_fd, name, limit=-1):
    """Read a direct control file under `dir_fd` without following links."""
    return _read_regular(name, dir_fd, os.O_NOFOLLOW, "utf-8", limit)


def _read_counter(path, encoding=None):
    return _read_regular(path, None, 0, encoding or locale.getpreferredencoding(False))


def _stamp(text, stamped):
    """`text`, noting in `stamped` when it was read: parsing or checks after must not
    stretch its counter's interval."""
    if stamped is not None and text is not None:
        stamped.append(time.monotonic_ns())
    return text


def _slice_cpu_quota(cgroup):
    """The cgroup's finite positive CPU quota in cores, or None when it sets none.

    `max` sets none.
    """
    if cgroup is None:
        return None
    try:
        return _parse_cpu_max((cgroup / "cpu.max").read_text(), direct=True)
    except (OSError, ValueError):
        return None


def _affinity_mask():
    try:
        return frozenset(os.sched_getaffinity(0)) or None
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def _affinity_cpus():
    """This process's CPU affinity count, or None where unavailable."""
    return len(mask) if (mask := _affinity_mask()) else None


def _processor_rows():
    """Each processor's number and tick counters as text, with the line they came from."""
    for line in (PROC / "stat").read_text().splitlines():
        fields = line.split()
        if fields and fields[0].startswith("cpu") and fields[0][3:].isdigit():
            yield int(fields[0][3:]), fields[1:], line


def _total_idle(counters):
    """Total and idle ticks. The guest counters after the eighth are already in user time."""
    return sum(counters[:8]), sum(counters[3:5])


def _cpu_ticks():
    """Total and idle ticks per processor, leaving out any row too short to give them."""
    try:
        return {cpu: _total_idle(list(map(int, fields[:8])))
                for cpu, fields, _ in _processor_rows() if len(fields) >= 4}
    except (OSError, ValueError):
        return {}


def _exact_cpu_ticks(cpus):
    """Every tick counter of each of `cpus`, failing unless each has exactly one row, written as
    the kernel writes it."""
    ticks = {}
    for cpu, fields, line in _processor_rows():
        if cpu not in cpus:
            continue
        counters = tuple(map(int, fields))
        if (cpu in ticks or len(counters) < 8 or min(counters) < 0 or max(counters) >= 1 << 64
                or line != " ".join(map(str, (f"cpu{cpu}", *counters)))):
            raise ValueError
        ticks[cpu] = counters
    if ticks.keys() != cpus:
        raise ValueError
    return ticks


def _idle_cores(before, after):
    """Cores left idle between two `_exact_cpu_ticks` of the same processors, failing on a counter
    that went back or a processor that did not tick."""
    shares = []
    for cpu, start in before.items():
        # Each counter alone: in a sum, one that went up hides another's reset.
        gains = [now - then for then, now in zip(start, after[cpu], strict=True)]
        if min(gains) < 0:
            raise ValueError
        total, idle = _total_idle(gains)
        shares.append(idle / total)    # no tick at all fails here, as a division by zero
    return math.fsum(shares)


def _mask_busy(before, after, mask, fallback):
    busy = 0.0
    for cpu in mask:
        if cpu not in before or cpu not in after:
            return fallback
        total, idle = (end - start for start, end in zip(before[cpu], after[cpu]))
        if total <= 0 or not 0 <= idle <= total:
            return fallback
        busy += (total - idle) / total
    return busy


def _runs_cpu_groups(slice_dir, cpu_dir, cgroup_root):
    """Runs path directories with their open descriptors. Single and unrelated slices keep
    the direct cpu.max reader."""
    if cpu_dir is None:
        return
    slice_path, cpu_path = Path(cpu_dir if slice_dir is None else slice_dir), Path(cpu_dir)
    if cpu_path.absolute() == slice_path.absolute():
        yield from _cpu_path(cpu_path)
        return
    root = cgroup_path("", cgroup_root)
    bases = [root, root.absolute()]
    norm_root = Path(os.path.abspath(root))
    try:
        if norm_root not in bases and os.path.samefile(root, norm_root):
            bases.append(norm_root)
    except OSError:
        pass
    slice_rel, cpu_rel = (next((c.relative_to(b) for c in (p, p.absolute())
                                for b in bases if c.is_relative_to(b)), None)
                          for p in (slice_path, cpu_path))
    if slice_rel is not None and cpu_rel is not None:
        if any(p in ("", ".", "..") or "/" in p or "\0" in p
               for p in (*slice_rel.parts, *cpu_rel.parts)):
            return
        if slice_rel == cpu_rel:
            yield from _cpu_path(cpu_path)
            return
    if (slice_rel is None or cpu_rel is None
            or cpu_rel.parts[:len(slice_rel.parts)] != slice_rel.parts):
        yield from _cpu_path(cpu_path)
        yield from _cpu_path(slice_path)
        return
    yield from _cpu_path(root, cpu_rel.parts)


def _cpu_path(root, parts=None, *, target=None):
    """Walk direct children, yielding each level or just the requested target if reached."""
    if target is not None:
        parts = target.relative_to(root).parts
    dir_flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    try:
        dir_fd = os.open(root, dir_flags)
    except OSError:
        return
    group = root
    try:
        if target is None:
            yield root, dir_fd, parts is None
        for part in parts or ():
            try:
                next_fd = os.open(part, dir_flags | os.O_NOFOLLOW, dir_fd=dir_fd)
            except OSError:
                return
            os.close(dir_fd)
            dir_fd = next_fd
            if target is None:
                group = group / part
                yield group, dir_fd, False
        if target is not None:
            yield target, dir_fd, False
    finally:
        os.close(dir_fd)


def _cpu_identity(group, fd=None):
    try:
        info = group.stat() if fd is None else os.fstat(fd)
    except OSError:
        return None
    return info.st_dev, info.st_ino


def _direct_group(path, root=None, identities=None):
    root = root or cgroup_path()
    # Each runnable count visits all peers. Only identity comparisons need ancestor paths.
    walk = (_cpu_path(root, target=path) if identities is None
            else _cpu_path(root, path.relative_to(root).parts))
    for group, fd, _ in walk:
        if identities is not None:
            expected = identities.get(group)
            if expected is None or _cpu_identity(group, fd) != expected:
                return
        if group == path:
            yield fd


def _effective_cpus(path, root, cpus, identity):
    """The processors the group at `path`, still `identity`, may use; empty where that is unknown.
    The kernel lists them only for a group given the cpuset controller, and the nearest one above
    says it for those below."""
    listed, last = [], None
    for group, fd, _ in _cpu_path(root, path.relative_to(root).parts):
        count = _parse_cpuset_effective(_read_cgroup_file(fd, "cpuset.cpus.effective"), ranges := [])
        if count is not None and count <= cpus:    # a bad list, longer than the host, is never spelled out
            listed = ranges
        last = group, _cpu_identity(group, fd)
    return frozenset(cpu for span in listed for cpu in span) if last == (path, identity) else frozenset()


def _direct_identity(path):
    return next((_cpu_identity(path, fd) for fd in _direct_group(path)), None)


def _cpu_identities(cgroup_file, cgroup_root, slice_dir, cpu_dir):
    """Sample even uncapped ancestors: a limit can appear during the window."""
    return {group: _cpu_identity(group, fd)
            for path in (_runs_cpu_groups(slice_dir, cpu_dir, cgroup_root),
                         _check_cpu_groups(cgroup_file, cgroup_root))
            for group, fd, _ in path}


def _cpu_path_limit(path, cpus, groups, masks=None):
    """Read shared ancestors once, retaining each ceiling with the group it caps."""
    limits = []
    for group, fd, direct in path:
        key = (_cpu_identity(group, fd) or group) if groups is not None else None
        if groups is not None and key in groups:
            text, ceilings = groups[key]
            # Only a link can give the direct slice a CPU quota the caller walk refused.
            if direct and text is None:
                try:
                    os.readlink("cpu.max", dir_fd=fd)
                except OSError:
                    continue
        else:
            text, ceilings = None, set()
            if not direct:
                text = _read_cgroup_file(fd, "cpu.max")
                mask = _parse_cpuset_effective(_read_cgroup_file(fd, "cpuset.cpus.effective"), ranges := [])
                if mask is not None and (cpus is None or mask < cpus):
                    ceilings.add(mask)
                    if masks is not None:
                        masks.setdefault(frozenset(cpu for span in ranges for cpu in span), group)
        if direct and text is None:
            text = _read_regular("cpu.max", fd, 0, "utf-8")
        if groups is not None:
            groups[key] = text, ceilings
        if (cpu_quota := _parse_cpu_max(text, direct=direct)) is not None:
            ceilings.add(cpu_quota)
        if not direct and ceilings:
            limits.append(min(ceilings) if cpus is None else min(cpus, *ceilings))
        elif cpu_quota is not None:
            limits.append(cpu_quota)
    return min(limits, default=None)


def _check_cpu_groups(cgroup_file, cgroup_root):
    if relative := _usable_cgroup(process_cgroup(cgroup_file=cgroup_file)):
        yield from _cpu_path(cgroup_path("", cgroup_root), Path(relative).parts[1:])


def _check_cpu_limit(cgroup_file=None, cgroup_root=None, cpus=None, groups=None):
    """This process's tightest CPU ceiling, including its affinity."""
    limit = _cpu_path_limit(_check_cpu_groups(cgroup_file, cgroup_root), cpus, groups)
    affinity = _affinity_cpus()
    if affinity is None:
        return limit
    return min(value for value in (affinity, limit, cpus) if value is not None)


def _caller_cpu_limit(cgroup_file=None, cgroup_root=None):
    """This process's tightest finite positive CPU ceiling in cores, or None: its affinity
    mask count when available and every finite positive `cpu.max` cap from its unified
    cgroup up through the cgroup root."""
    limits = [affinity] if (affinity := _affinity_cpus()) is not None else []
    relative = process_cgroup(cgroup_file=cgroup_file)
    if (relative and relative.startswith("/") and "\0" not in relative
            and {".", ".."}.isdisjoint(relative.split("/"))):
        root = cgroup_path(cgroup_root=cgroup_root)
        current = cgroup_path(relative, cgroup_root=cgroup_root)
        while True:
            cap = _slice_cpu_quota(current)
            if cap is not None:
                limits.append(cap)
            if current == root:
                break
            current = current.parent
    return min(limits, default=None)


# Whether a ceiling's control file says what one does; `max` sets none.
_MEMORY_CEILING = re.compile(r"(max|[0-9]+)\n?").fullmatch
_CEILINGS = {"cpu.max": lambda text: re.fullmatch(r"max [0-9]+\n?", text) or _parse_cpu_max(text),
             "cpuset.cpus.effective": _parse_cpuset_effective,
             "memory.high": _MEMORY_CEILING, "memory.max": _MEMORY_CEILING}


def _file_present(name, dir_fd=None):    # OSError where the lookup itself fails
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def says_memory_pressure(cgroup):
    """Whether the cgroup has a memory pressure file: a reading of None from one is unread, not
    none kept.  OSError where the lookup itself fails."""
    return _file_present(cgroup / "memory.pressure")


def _cpu_ceiling_files(fd):
    """Both ceilings for comparison and the finite cap, failing on any unreadable file."""
    def read(name):
        if not _file_present(name, fd):
            return None
        text = _read_cgroup_file(fd, name)
        if text is None:
            raise ValueError
        return text

    maximum, cap = read("cpu.max"), None
    if maximum is not None and not re.fullmatch(r"max [1-9][0-9]*\n?", maximum):
        cap = _parse_cpu_max(maximum)
        if cap is None:
            raise ValueError
    return maximum, read("cpuset.cpus.effective"), cap


def ceiling_files(slice_dir, cpu_dir):
    """What bounds a check here and the runs' `cpu_dir()` in `slice_dir()`, as read now: this
    process's cgroup and affinity, the CPU limits as a sample reads them (`_cpu_limits`), each
    ceiling's file around both, the memory caps above this process in MiB, and whether the slice
    has a memory pressure file; {} under an injected snapshot.  None where any of it cannot be
    read, such a file there but unreadable or unlike a ceiling included, which the readers here
    take for none: only a missing controller sets none."""
    if _injected() is not None:
        return {}

    sl, cd, own, affinity = slice_dir(), cpu_dir(), process_cgroup(), _affinity_cpus()
    if own is None or affinity is None and hasattr(os, "sched_getaffinity"):
        return None
    said = {"own": own, "affinity": affinity, "memory": []}
    try:
        for walk in (_check_cpu_groups(None, None), _runs_cpu_groups(sl, cd, None)):
            for group, fd, _ in walk:
                if group in said:
                    continue
                said[group] = _cpu_identity(group, fd)
                for name, sets in _CEILINGS.items():
                    if not _file_present(name, fd):
                        continue
                    if not sets(text := _read_cgroup_file(fd, name) or ""):
                        return None
                    said[group, name] = text
                    if (name.startswith("memory.") and text.strip() != "max"
                            and cgroup_path(own).is_relative_to(group)):
                        said["memory"].append((str(group), int(text) / (1024 * 1024)))
        said["pressure"] = says_memory_pressure(sl)
    except OSError:
        return None
    said["cpu"] = _cpu_limits(sl, cd, rates={}, identities={})
    return said if cgroup_path(own) in said else None


def _cpu_usec(path, stalled="full"):
    """Cumulative microseconds, or None where unread: a cgroup's on a CPU (`cpu.stat`
    `usage_usec`), or, for a cgroup's `cpu.pressure`, those it stood still for want of one
    (`full` `total`: none of its threads ran; `some`: one ready had none)."""
    return _usec_read(path, stalled)[0]


def _group_text(file, verify=False, *, identities=None, within=None, root=None, stamped=None):
    """Linked files still supply legacy readings. Only a direct file verifies its group."""
    if isinstance(within, Path):    # a direct walk without a sibling weight comparison
        root = within
    if root is not None:
        for fd in _direct_group(file.parent, root, identities):
            return _stamp(_read_cgroup_file(fd, file.name), stamped), _cpu_identity(file.parent, fd)
        return None, None
    if not verify and identities is None:
        return _stamp(_read_counter(file), stamped), None
    if file.is_symlink():
        return _stamp(_read_counter(file, "utf-8"), stamped), None
    if within is None:
        root, parts = file.parent, ()
    else:
        root, parts, sibling, expected, caller, cgroup_file, own = within
    parent = root.joinpath(*parts)
    for group, fd, _ in _cpu_path(root, parts):
        if within is None:
            return _stamp(_read_cgroup_file(fd, file.name), stamped), _cpu_identity(group, fd)
        # A slice alias can change between listing siblings, reading the total and this walk.
        if group == root and not (expected == identities.get(root) == _cpu_identity(root, fd)):
            break
        if group != parent:
            continue
        with _cpu_child(fd, sibling) as child:
            if child is None:
                break
            # Either scope can change priority during this counter read.
            before = _still_yielding(child, fd, caller, cgroup_file, own)
            text = _stamp(_read_cgroup_file(child, file.name), stamped)
            if before and _still_yielding(child, fd, caller, cgroup_file, own):
                return text, _cpu_identity(file.parent, child)
            return text, None
    return _stamp(_read_counter(file, "utf-8"), stamped), None


def _usec_read(path, stalled="full", identities=None, *, hold=False, within=None, stamped=None):
    """`_cpu_usec` and, from the same read, the kernel's whole count where it is unambiguous,
    else None: every row in the kernel's own form and ending in a newline, the counter's row
    once, its count below 2**64.  Samples retain legacy decimals without making them kernel counts;
    non-finite values are unread.  `hold` names in `identities` a group it does not name yet."""
    pressure = path.name == "cpu.pressure"
    avg = r"[0-9]+\.[0-9]{2}"
    name, key, form = ((f"{stalled} ", "(?:some|full) ",
                        rf"avg10={avg} avg60={avg} avg300={avg} total=([0-9]{{1,20}})")
                       if pressure else ("usage_usec", "[a-z0-9_.]+", " ([0-9]{1,20})"))
    try:
        file = path if pressure else path / "cpu.stat"
        text, identity = _group_text(file, identities=identities, within=within, stamped=stamped)
        if hold and identity is not None:
            identities.setdefault(file.parent, identity)
        same = identities is None or (identity is not None
                                      and identities.get(file.parent) == identity)
        rows = [line for line in (text or "").splitlines() if line.startswith(name)]
        raw = rows[0].rsplit("total=", 1)[1] if pressure else rows[0].split()[1]
        value = float(raw)
    except (OSError, ValueError, IndexError):
        return None, None
    if not math.isfinite(value):
        return None, None
    try:
        # Keep kernel u64 integers exact so large counters subtract cleanly before float division.
        whole = int(raw)
    except ValueError:
        whole = None
    if whole is not None and 0 <= whole < 2 ** 64:
        value = whole
    elif stamped is not None:
        from decimal import Decimal
        from fractions import Fraction

        # Rounding either endpoint can turn equal gains into excess wait across scopes.
        value = Fraction(Decimal(raw)) if value else Fraction(0)
    exact = (same and len(rows) == 1 and re.fullmatch(f"(?:{key}{form}\n)*", text)
             and re.fullmatch(name + form, rows[0]))
    return value, value if exact and isinstance(value, int) else None


class _Rates(dict):
    """Each cgroup's CPU use in cores over one window; `steady` names those whose count read exact
    at both ends (`_usec_read`) and did not step back, as one made again in the window does.
    `deltas` holds each counter's gain over its own interval as an exact integer ratio, so sums and
    differences across intervals divide once rather than accumulating floating-point roundoff."""
    steady = frozenset()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.deltas = {}


def _rate_from_delta(delta, elapsed_ns):
    """Cores over `elapsed_ns` nanoseconds from `delta` microseconds, rounding after division."""
    if delta == 0:
        return 0.0
    try:
        if not isinstance(delta, int) and not math.isfinite(delta):
            return math.inf
        if isinstance(elapsed_ns, int):
            return float((delta * 1000) / elapsed_ns)
        return delta / (elapsed_ns / 1000)
    except (OverflowError, ZeroDivisionError):
        return math.inf


def _combine_rates(rates, plus, minus=(), *, clamp=False):
    """Sum `plus` less `minus` in cores. From `_sample_cpu`, each counter's exact gain over its own
    interval (`_Rates`) adds in adjacent pairs to keep terms small and divides once, so equal use
    reads as equal however its parts split: float sums make 0.4 + 0.8 exceed 1.2."""
    if isinstance(rates, _Rates) and all(key in rates.deltas for key in (*plus, *minus)):
        terms = [rates.deltas[key] for key in plus]
        terms += [(-num, den) for num, den in (rates.deltas[key] for key in minus)]
        while len(terms) > 1:
            carry = terms[-1:] if len(terms) % 2 else []
            pairs = zip(terms[::2], terms[1::2])
            terms = [(a * d + c * b, b * d) for (a, b), (c, d) in pairs] + carry
        num, den = terms[0] if terms else (0, 1)
        if clamp and num <= 0:
            return 0.0
        value = _rate_from_delta(num, den)
        if math.isfinite(value):
            return value
    value = sum(rates[p] for p in plus) - sum(rates[p] for p in minus)
    return max(0.0, value) if clamp else value


def _sample_cpu(cgroups=(), pressure_paths=(), delay=0.1, identities=None, paths=None, *, during=None):
    """Sample CPU use rates (`_cpu_usec`) and live `some` CPU stall percentage over one window.

    Each counter stamps `monotonic_ns` right after its read so slow reads cannot skew peers.
    A counter that stepped back reads as no use, and only `steady` ones (`_Rates`) as exact.
    """
    def read_groups(groups, hold=False):
        found = {}
        for group in groups:
            stamped = []
            read = _usec_read(group, identities=identities, hold=hold, stamped=stamped,
                              within=paths.get(group) if paths else None)
            if read[0] is not None:
                found[group] = read, stamped[0]
        return found

    def read_stalls(paths):
        found = {}
        for path in paths:
            stamped = []
            value = _pressure_total(path, stamped=stamped)
            if value is not None:
                found[path] = value, stamped[0]
        return found

    def intervals(first, second):
        for key, (end, end_ns) in second.items():
            value, start_ns = first[key]
            # Subtract integer nanoseconds before converting so long uptimes keep precision.
            elapsed_ns = end_ns - start_ns
            if _number(elapsed_ns) is not None and elapsed_ns > 0:
                yield key, value, end, elapsed_ns

    # A group none named is held to the directory its first read finds.
    first_rates = read_groups(cgroups, hold=True)
    first_stalls = read_stalls(pressure_paths)
    # A caller's measurement must run exactly once, even without a single readable counter.
    if during is not None:
        during()
    elif first_rates or first_stalls:
        time.sleep(delay)
    second_rates = read_groups(first_rates)
    second_stalls = read_stalls(first_stalls)

    rates, steady = _Rates(), set()
    for group, (value, start), (end, finish), ns in intervals(first_rates, second_rates):
        if ns / 1000 <= 0:
            continue
        delta = 0 if end <= value else end - value
        rate = _rate_from_delta(delta, ns)
        if math.isfinite(rate):
            rates[group] = rate
            num, den = delta.as_integer_ratio()
            rates.deltas[group] = num, den * ns
            if start is not None and finish is not None and start <= finish:
                steady.add(group)
    rates.steady = frozenset(steady)
    stalls = []
    for _, value, end, ns in intervals(first_stalls, second_stalls):
        if end >= value and ns / 1_000_000_000 > 0:
            stall = _rate_from_delta((end - value) * 100, ns)
            if math.isfinite(stall):
                stalls.append(stall)
    return rates, max(stalls, default=None)


def _cpu_rates(cgroups, delay=0.1, identities=None, paths=None):
    """Each readable cgroup's live CPU use in cores, and each named `cpu.pressure`'s cores'
    worth of standing still for want of one (`_cpu_usec`), from one shared sample window.

    Two samples around a tenth of a second of sleep: the rate over the
    measured window.  A single sample is cumulative since the cgroup was made, which says
    nothing live; dividing by the measured elapsed rather than the requested sleep keeps
    a delayed wakeup from overestimating.  A cgroup unreadable at either sample is left out,
    and only `steady` ones (`_Rates`) are exact.
    """
    return _sample_cpu(cgroups, delay=delay, identities=identities, paths=paths)[0]


def cpu_held_usec(cgroup):
    """Cumulative microseconds the cgroup at that directory was on a CPU or had a task ready for
    one and none (its `cpu.pressure` `some` total, none where unread), or None where its use is
    unread: a thread that never sleeps holds a core whether it is given it or waits."""
    used = _cpu_usec(cgroup)
    if used is None:
        return None
    held = used + (_cpu_usec(cgroup / "cpu.pressure", "some") or 0)
    return held if math.isfinite(held) else None


def cpu_ticks(cgroup):
    """{"pid start": (clock ticks it has spent on a CPU, those of the children it waited for, its
    parent's pid)} of each process in the cgroup at that directory, or under it, that can be
    read: its start tells a pid used again from the one read before."""
    ticks = {}
    for pid in cgroup_pids(cgroup.relative_to(cgroup_path()).as_posix()):
        try:
            fields = _stat_fields(PROC / str(pid))
            own, own_kernel, theirs, theirs_kernel = map(int, fields[11:15])
            ticks[f"{pid} {fields[19]}"] = own + own_kernel, theirs + theirs_kernel, int(fields[1])
        except (OSError, ValueError, IndexError):
            continue
    return ticks


def words(pid):
    """The words that process was started with; [] where it is gone or a zombie."""
    try:
        line = (PROC / str(pid) / "cmdline").read_bytes().decode(errors="replace")
    except OSError:
        return []
    return line.removesuffix("\0").split("\0") if line else []


def command(pid):
    """That process's command as one line; "" where it is gone or a zombie."""
    return " ".join(" ".join(words(pid)).split())


CPU_WEIGHT_MAX = 10    # the top cpu.weight in the runs' slice, a line's check's: `run.yield_cpu`
KERNEL_WEIGHT_MAX = 10000


def _top_weight(own):
    """Only the runs slice has a lower top. A run started without a scope can still be in a seat."""
    # systemd separates slice components with dashes (`orch.run_slice_name`).
    if own and Path(own).parent.name.rpartition("-")[2] == "runs.slice":
        return CPU_WEIGHT_MAX
    return KERNEL_WEIGHT_MAX


def _direct_weight(text):
    try:
        value = int(text or "")
    except ValueError:
        return None
    if 0 <= value <= KERNEL_WEIGHT_MAX and text in (str(value), f"{value}\n"):
        return value
    return None


@contextmanager
def _cpu_child(dir_fd, name):
    dir_flags = (getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
                 | getattr(os, "O_CLOEXEC", 0))
    try:
        child_fd = os.open(name, dir_flags, dir_fd=dir_fd)
    except OSError:
        yield None
        return
    try:
        yield child_fd
    finally:
        os.close(child_fd)


def _dir_cpu_weight(fd):
    return _direct_weight(_read_cgroup_file(fd, "cpu.weight"))


def _still_yielding(child, parent, caller, cgroup_file, own):
    if process_cgroup(cgroup_file=cgroup_file) != own:
        return False
    top = _top_weight(own)
    with _cpu_child(parent, caller) as fd:
        if fd is None or _dir_cpu_weight(fd) != top:
            return False
    weight = _dir_cpu_weight(child)
    return weight is not None and weight < top


def _cpu_weight(cgroup, weights=None, *, root=None):
    try:
        if weights is None:
            return int(_read_counter(cgroup / "cpu.weight") or "")
        weights[cgroup] = None
        text, identity = _group_text(cgroup / "cpu.weight", True, root=root)
        if identity and (value := _direct_weight(text)) is not None:
            weights[cgroup] = value, identity
            return value
        return int(text or "")     # keep int's permissive reading for existing fields
    except (OSError, ValueError):
        return None


def _building(runs, observed=None):
    """The runs slice's scopes but those at the top weight, a line's check (`land.start_line`,
    `deliver.landing_weight`) and what a seat marked first runs (`run.weigh`): these outweigh every
    other for the CPU, so they never stand waiting behind them.
    None where the slice or a scope's weight cannot be read, as that scope may be at the top."""
    try:
        weights = {scope: _cpu_weight(scope, observed) for scope in runs.iterdir() if scope.is_dir()}
    except OSError:
        return None
    if None in weights.values():
        return None
    return [scope for scope, weight in weights.items() if weight < CPU_WEIGHT_MAX]


def building_cpu(runs, *, during):
    """(used, waited) in cores for lower-weight builders (`_building`) across `during()`, or
    (None, None) where readings are injected, no builders are found, the builder set changes
    across `during()`, or any counter is missing, ambiguous, reset, or moved.  `during()` runs
    once even when nothing is sampled."""
    if _injected() is not None:
        during()
        return None, None
    runs = runs() if callable(runs) else runs
    before = {}
    scopes = _building(runs, before) if runs is not None else None
    if not scopes or any(before.get(scope) is None for scope in scopes):
        during()
        return None, None
    identities = {scope: before[scope][1] for scope in scopes}
    stalls = [scope / "cpu.pressure" for scope in scopes]
    targets = [*scopes, *stalls]
    rates, _ = _sample_cpu(targets, identities=identities, during=during)
    after = {}
    if (not rates.steady.issuperset(targets)
            or (now := _building(runs, after)) is None
            or set(now) != set(scopes)
            or any(after.get(scope) is None or after[scope][1] != identities[scope]
                   for scope in scopes)):
        return None, None
    return _combine_rates(rates, scopes), _combine_rates(rates, stalls)


def _yielding(cgroup_file=None, cgroup_root=None, weights=None, *, within=None, own=None):
    """Map yielding siblings to their paths from `within`, or None for a host-wide count.
    Return None where this process takes no CPU from its siblings.

    The kernel shares a parent's CPU among its busy children by weight, so a cgroup at the
    top weight gets nearly all the CPU its lower-weighted siblings would use; siblings at its
    own weight share alike. See also _idle_peers for the parent itself. None at any lower own
    weight, or where the cgroups cannot be read.
    """
    read = _cpu_weight if weights is None else functools.partial(
        _cpu_weight, weights=weights, root=cgroup_path("", cgroup_root) if own else None)
    caller = own or _usable_cgroup(process_cgroup(cgroup_file=cgroup_file))
    if not caller:
        return None
    path = cgroup_path(caller, cgroup_root)
    top = _top_weight(caller)
    if own is None and read(path) != top:    # otherwise already measured at top weight
        return None
    try:
        # Walk from the measured slice without following links at either counter read.
        if within is not None:
            within = Path(within)
            root = within.resolve(strict=True)
            parts = path.parent.resolve(strict=True).relative_to(root).parts
            identity = _cpu_identity(root)
            if identity is None:
                return None
        siblings = [sibling for sibling in path.parent.iterdir()
                    if sibling.name != path.name and sibling.is_dir()]
    except (OSError, RuntimeError, ValueError):
        return None
    return {sibling: (within, parts, sibling.name, identity, path.name, cgroup_file, caller)
            if within is not None else None
            for sibling in siblings
            if (weight := read(sibling)) is not None and weight < top}


def _idle_peers(group, root, *, chosen=None):
    """Idle peers yield even to the lowest-weight runs. Only the shared budget also
    measures the tests promoted by roundloop._QuickTests.promote."""
    if root not in group.parents:
        return {}
    def idle(path):
        for fd in _direct_group(path, root):
            text = _read_cgroup_file(fd, "cpu.idle")
            identity = _cpu_identity(path, fd)
            if text and text.strip() == "1":
                return identity
            if (chosen is not None and identity and text in ("0", "0\n")
                    and re.fullmatch(r"chosen-[1-9][0-9]*-[0-9a-f]{24}", path.name)
                    and _dir_cpu_weight(fd) == 1000):
                chosen[path] = identity
    try:
        if not idle(group):
            return {peer: identity for peer in group.parent.iterdir()
                    if peer != group and peer.is_dir() and (identity := idle(peer))}
    except OSError:
        if chosen is not None:
            chosen.clear()
            return None    # a partial listing invalidates only the shared budget
    return {}


def _priority_layout(cgroup_file, whole, slice_dir, runs):
    """Those yielding, and the layout in which they are exactly the builders, if known."""
    weights = {}
    lower = _yielding(cgroup_file, whole, weights, within=runs)
    if lower is None or slice_dir is None or None in weights.values():
        return lower, None
    caller = next(iter(weights))     # _yielding checks this one before listing any siblings
    try:
        # Follow links before interpreting '..'. Only the root may be an alias.
        root, parent, home, own = (p.resolve(strict=True) for p in (whole, slice_dir, runs, caller))
        if parent not in home.parents or own.parent != home:
            return lower, None
        for path, real in ((slice_dir, parent), (runs, home), (caller, own)):
            if path.absolute() not in (real, whole.absolute() / real.relative_to(root)):
                return lower, None
        identities = {}
        for path in (whole, slice_dir, runs, *weights):
            info = path.stat(follow_symlinks=path not in weights)
            identities[path] = info.st_dev, info.st_ino
            if path in weights and identities[path] != weights[path][1]:
                return lower, None
        chosen = {}
        idle = _idle_peers(caller.parent, whole, chosen=chosen if _top_weight(caller) == CPU_WEIGHT_MAX else None)
        if idle or chosen:
            # A peer can keep its inode under a replacement ancestor. Use the same paths
            # through whole as the counter walk, even when slice_dir is resolved.
            identities[whole / parent.relative_to(root)] = identities[slice_dir]
            for ancestor in caller.parent.parents:
                if ancestor == whole:
                    break
                if ancestor not in identities:
                    identities[ancestor] = _cpu_identity(ancestor)
        return lower, (identities | (idle or {}) | chosen, idle, chosen, root, parent, home, caller, weights)
    except (OSError, ValueError, RuntimeError):
        return lower, None


def _kept_from_rates(rates, slice_dir, lower):
    steady = getattr(rates, "steady", ())
    if slice_dir not in steady:
        return rates.get(slice_dir)
    return _combine_rates(rates, (slice_dir,), [s for s in lower if s in steady], clamp=True)


def kept_cpu(slice_dir, delay=0.1):
    """The slice's live CPU use this process cannot take for itself, or None where it takes none.

    Its own use is its own, and what the siblings that yield to it use is its for the taking
    (`_yielding`); the rest of the slice's use stays.  The slice and those siblings are read in
    one sample window, so a burst between two readings cannot erase use another holds.  Beside
    injected readings it needs both an injected cgroup tree and membership to avoid reading
    the real machine.
    """
    if os.environ.get("AK_HOST_READINGS") and not (
            os.environ.get("AK_CGROUP_ROOT") and os.environ.get("AK_CGROUP_FILE")):
        return None
    if callable(slice_dir):
        slice_dir = slice_dir()
    lower = _yielding(within=slice_dir) if slice_dir is not None else None
    if lower is None:
        return None
    target = Path(slice_dir)
    rates = _cpu_rates([target, *lower], delay, identities={}, paths=lower)
    return _kept_from_rates(rates, target, lower)


def _injected_cpu_room(readings, *, every_thread=False):
    name = "cpu_wanted"
    if name not in readings and (every_thread or os.environ.get("AK_CGROUP_FILE") and _counts_every_thread()):
        name = "procs_running"
    wanted = _reading(readings, name)
    cpus = _reading(readings, "cpus", "nproc")
    if every_thread:
        return None if wanted is None or wanted < 0 or cpus is None or cpus <= 0 else cpus - wanted
    return None if wanted is None else (cpus or 1) - wanted


def cpu_room():
    """The host's cores less the threads that want one now, or None where it shows no such count.

    The threads on a CPU or ready for one on the whole host (`/proc/stat`'s `procs_running`),
    less those yielding on both sides of each look (`_yielding_now`), the mean of five looks
    over a second: work waiting for a core costs more CPU, and fails more, the more threads
    wait, while CPU used never passes the cores.  None below the top CPU weight, where this
    process yields itself, or where the cgroups cannot be read, but where every thread counts
    (`_counts_every_thread`).  Injected readings give the threads as `cpu_wanted`, with no look;
    without it, as their `procs_running` where every thread counts for an injected membership
    (AK_CGROUP_FILE), as an injected snapshot never reads the real machine's.
    """
    if (readings := _injected()) is not None:
        return _injected_cpu_room(readings)
    wanted = []
    for look in range(5):
        if look:
            time.sleep(0.25)
        if (before := _yielding_now()) is None or (running := _procs_running()) is None:
            return None
        threads = {scope: _ready(scope, identity) for scope, (_, identity) in before.items()}
        if (after := _yielding_now()) is None:
            return None
        # A thread can appear in two siblings during migration. Either can still yield.
        steady = before.items() & after.items()
        ready = set().union(*(threads[scope] for scope, _ in steady))
        wanted.append(max(0, running - len(ready)))
    return (cpu_count() * len(wanted) - sum(wanted)) / len(wanted)


def runnable_cpu_room():
    """The host's measured cores less every runnable thread now, or None where unread or invalid.

    Reads `/proc/stat`'s `procs_running` once with no sleep and without subtracting yielding peers:
    work in an idle group outside the caller's slice cannot reclaim them, and the chosen-test
    scheduler cannot pause for sampling.  Injected readings give `cpu_wanted` when present, else
    `procs_running`, requiring measured positive `cpus`/`nproc`.
    """
    if (readings := _injected()) is not None:
        return _injected_cpu_room(readings, every_thread=True)
    cpus = _number(os.cpu_count())
    if cpus is None or cpus <= 0:
        return None
    running = _number(_procs_running())
    return None if running is None or running < 0 else cpus - running


def _yielding_now():
    """Map yielding siblings to caller and sibling identities, or None for unknown CPU room."""
    def caller():
        text, weights = _cgroup_text() or "", {}
        own = _usable_cgroup(_unified(text))
        path = cgroup_path(own) if own else None
        weight = _cpu_weight(path, weights, root=cgroup_path()) if path else None
        after = _cgroup_text() or ""
        scope = None
        top = _top_weight(own)
        if weight == top and weights[path] and _unified(after) == own:
            scope = own, weights[path][1]
        # On a move the closing unified row names the destination, not the group weighed.
        # A separate manager row could have held the caller when its weight fell.
        legacy = (row for row in after.split("\n") if not row.startswith("0::"))
        held = _manager_holds(text.split("\n")) or _manager_holds(legacy)
        return scope, held, weight is not None and weight < top

    scope, held, below = caller()
    weights = {}
    # The hierarchy root has no siblings, even if its mount point does.
    lower = _yielding(weights=weights, own=scope[0]) if scope and scope[0] != "/" else {}
    last, now_held, now_below = caller()
    if (held and below) or (now_held and now_below):
        return None
    # A linked ancestor can preserve both inodes without showing direct membership.
    if not scope or last != scope or _direct_identity(cgroup_path(scope[0])) != scope[1]:
        return {}
    if lower is None:
        return None if held or now_held else {}
    yielding = {sibling: (scope, weights[sibling][1]) for sibling in lower
                if weights[sibling] and _direct_identity(sibling) == weights[sibling][1]}
    if scope[0] != "/":
        peers = _idle_peers(cgroup_path(scope[0]).parent, cgroup_path())
        yielding.update({peer: (scope, identity) for peer, identity in peers.items()})
    return yielding


def _counts_every_thread():
    """Whether no scope yields to this process and it to none, so every thread that wants a core
    is its rival: no user manager holds it (`user_manager_holds`), or its own cgroup shows no CPU
    weight, as under a manager the CPU controller is not delegated to (cgroup v1, older systemd).
    Beside injected readings only an injected cgroup tree (AK_CGROUP_ROOT) shows a weight."""
    if not user_manager_holds():
        return True
    if _injected() is not None and not os.environ.get("AK_CGROUP_ROOT"):
        return False
    own = process_cgroup()
    return not own or _cpu_weight(cgroup_path(own)) is None


def _procs_running():
    try:
        for line in (PROC / "stat").read_text().splitlines():
            if line.startswith("procs_running "):
                value = int(line.split()[1])
                return value if value >= 0 else None
    except (OSError, ValueError, IndexError):
        pass
    return None


class IdleReading(NamedTuple):
    """Nanoseconds since boot, the idle ticks of every processor, the ticks in a second."""
    boot_ns: int
    cpu_idle_ticks: int
    clk_tck: int

    @classmethod
    def of(cls, readings):
        """The reading `readings` give by name, None where any is not a whole number from 0 or
        the tick rate is 0, which no ticks turn into seconds."""
        if not isinstance(readings, dict):
            return None
        reading = cls(*(readings.get(name) for name in cls._fields))
        whole = all(type(number) is int and number >= 0 for number in reading)
        return reading if whole and reading.clk_tck else None


def idle_reading():
    """The host's `IdleReading`, or None where any of its numbers cannot be read.

    An instant cannot say whether a long run has room, while the kernel counts idle time
    itself: two readings minutes apart give the exact mean idle between them.  The numbers
    stay the kernel's whole ones, as seconds in floats compare unequal at their edges, and
    the boot clock is one no clock change steps.  Injected readings give them by their names.
    """
    readings = _injected()
    if readings is None:
        try:
            cpu = next(line.split() for line in (PROC / "stat").read_text().splitlines()
                       if line.startswith("cpu "))
            readings = {"boot_ns": time.clock_gettime_ns(time.CLOCK_BOOTTIME),
                        "cpu_idle_ticks": int(cpu[4]), "clk_tck": os.sysconf("SC_CLK_TCK")}
        except (OSError, ValueError, IndexError, StopIteration):
            return None
    return IdleReading.of(readings)


def _ready(cgroup, identity=None):
    """Distinct runnable thread IDs in this subtree, or an empty set if the walk or identity fails."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    ready, stack = set(), []
    try:
        if not (path := os.fsdecode(cgroup)):
            return set()
        target = Path(path)
        for fd in _direct_group(target, target.parent if identity is None else None):
            stack.append((os.open(".", flags, dir_fd=fd), None, None, None))
        while stack:
            fd, name, before, children = stack[-1]
            if before is None:
                before = os.fstat(fd)
                parent = stack[-2][2] if len(stack) > 1 else None
                expected = identity if parent is None else (parent.st_dev, name[1])
                if before.st_nlink == 0 or (expected and expected != (before.st_dev, before.st_ino)):
                    return set()
                has_threads, kids = False, []
                with os.scandir(fd) as entries:
                    for entry in entries:
                        if entry.name == "cgroup.threads":
                            has_threads = True
                        elif entry.is_dir(follow_symlinks=False):
                            kids.append((entry.name, entry.inode()))
                if has_threads:
                    threads = _read_cgroup_file(fd, "cgroup.threads")
                    if threads is None or not threads.isascii():
                        return set()
                    for thread in threads.split():
                        if thread == "0":
                            continue    # Linux emits 0 for threads outside this PID namespace
                        if not thread.isdigit() or thread[0] == "0":
                            return set()
                        if thread not in ready:
                            # /proc/<id>/task holds the threads of that id's group, so <id>'s own entry is there
                            task = proc_stat(thread, os.path.join(PROC, thread, "task"))
                            if task is not None and task.state == "R":
                                ready.add(thread)
                stack[-1] = (fd, name, before, children := iter(kids))
            child = next(children, None)
            if child is not None:
                stack.append((os.open(child[0], flags, dir_fd=fd), child, None, None))
            else:
                parent_fd = stack[-2][0] if len(stack) > 1 else None
                after = os.lstat(target) if parent_fd is None else os.lstat(name[0], dir_fd=parent_fd)
                if not os.path.samestat(before, after):
                    return set()
                os.close(stack.pop()[0])
        return ready if identity is None or _direct_identity(target) == identity else set()
    except (OSError, RecursionError):
        return set()
    finally:
        while stack:
            os.close(stack.pop()[0])


def _slice_memory(cgroup, *, strict=False):
    """(used, high, swap) of the cgroup in MB, used without reclaimable cache or swap.

    `memory.high` first, `memory.max` where high sets none;
    None where neither answers. `strict` takes the lower of the two, as the kernel kills at max
    below any high, and answers three Nones where one is there but cannot be read.
    """
    if cgroup is None:
        return None
    base = cgroup
    try:
        limits = _memory_limits(base)
        if strict and math.nan in limits:
            return None, None, None
        limits = [limit for limit in limits if limit is not None and limit is not math.nan]
        if not limits:
            return None
        high = min(limits) if strict else limits[0]
        return held_mb(base), high, _swap_mb(base)
    except OSError:
        return None


def charged_mb(cgroup):
    """A cgroup's memory in MB as its MemoryMax and MemoryHigh count it, cache included, or None
    where unread."""
    return _read_number(Path(cgroup) / "memory.current", bytes_to_mb=True)


def held_mb(cgroup, *, swap=False):
    """A cgroup's memory in MB less the file cache reclaim frees, or None where unread; with
    `swap`, what it swapped out too (`_swap_mb`)."""
    raw = _read_number(Path(cgroup) / "memory.current", bytes_to_mb=True)
    cache = _reclaimable_mb(Path(cgroup) / "memory.stat")
    swapped = _swap_mb(cgroup) if swap else 0.0
    return None if raw is None or cache is None else max(0.0, raw - cache) + swapped


def memory_throttle(cgroup):
    """What says whether a cgroup stands still at its own memory.high: (`held_mb`, that mark in
    MB, its memory stalls in percent (`_slice_pressure`)), None for each unread or not set."""
    cgroup = Path(cgroup)
    return (held_mb(cgroup), _read_number(cgroup / "memory.high", bytes_to_mb=True),
            _slice_pressure(cgroup, "memory"))


def own_cgroup():
    """This process's cgroup where it holds nothing but this process and what it started,
    or None: only there is a change in its memory this process's doing."""
    relative = process_cgroup()
    pids = (cgroup_pids(relative, complete=True) if relative else None) or []
    if os.getpid() not in pids:
        return None
    for pid in pids:
        seen = set()
        while pid != os.getpid():
            stat = proc_stat(pid, PROC)
            if stat is None or pid in seen:
                return None
            seen.add(pid)
            pid = stat.ppid
    return cgroup_path(relative)


def _injected():
    """AK_HOST_READINGS where it holds a JSON object, standing in for every reading of the host."""
    try:
        readings = json.loads(os.environ.get("AK_HOST_READINGS") or "null")
    except json.JSONDecodeError:
        return None
    return readings if isinstance(readings, dict) else None


def load_per_core():
    """The host's one-minute load for each of its cores; 0 where it keeps no load average."""
    readings = _injected()
    if readings is None:
        try:
            return os.getloadavg()[0] / cpu_count()
        except OSError:
            return 0
    return (_reading(readings, "load") or 0) / (_reading(readings, "cpus") or 1)


def disk_use(path):
    """(used, size) in MiB of the disk holding `path`, or None where that cannot be read.

    A guest's disk, such as a Mac's Linux machine's image growing on the Mac's own disk, grows
    only while its host has room, and stops the guest mid-write once it has none.  A folder
    the host shares through `virtiofs`, and WSL2's mount of the Windows drive its disk grows on
    (`_wsl_host_drive`), report that volume's free space: the disk has the least of its own free
    space and each such mount's left.  The disk is as large as what it holds and that room, as
    `df` counts it: the blocks it reserves for root are no room ak can use.
    """
    readings = _injected()
    if readings is None:
        try:
            disk = shutil.disk_usage(path)
        except OSError:
            return None
        used, free = disk.used / _MIB, disk.free / _MIB
    else:
        used, free = (_number(readings.get(f"disk_{name}_mb")) for name in ("used", "free"))
        if None in (used, free):
            return None
    return used, used + min((free, *_backing_readings(readings)))


def backing_free_mb():
    """Free MiB on the tightest backing volume alone, or None without a reading."""
    return min(_backing_readings(_injected()), default=None)


def _backing_readings(readings):
    if readings is not None:
        rooms = readings.get("virtiofs_free_mb")
        if isinstance(rooms, list):
            yield from filter(_usable_mb, rooms)
        return
    try:
        mounts = (PROC / "self/mounts").read_bytes().split(b"\n")
    except OSError:
        return                  # a host without /proc, a Mac, is no guest
    # The kernel parts a row's fields with a space and writes a path as its bytes, each space,
    # tab, newline or backslash in it as `\NNN`: any other byte, whatever it decodes to, is
    # the path's, and fsdecode keeps one no codec reads for statvfs to hand back.
    # WSL2 mounts every Windows drive as a `9p` share of `drvfs`, a USB stick's too: only the
    # one its disk grows on is the host's room, read once and only where such a share is.
    host_drive = functools.cache(_wsl_host_drive)
    for fields in (line.split(b" ") for line in mounts):
        windows = len(fields) > 3 and fields[2] == b"9p" and any(
            o == b"aname=drvfs" or o.startswith(b"aname=drvfs;") for o in fields[3].split(b","))
        if len(fields) > 2 and fields[2] == b"virtiofs" or windows:
            share = os.fsdecode(re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]),
                                       fields[1]))
            if windows and share != host_drive():
                continue
            try:
                room = shutil.disk_usage(share).free / _MIB
            except OSError:
                continue
            if _usable_mb(room):
                yield room


def _wsl_host_drive():
    """The absolute path `HOST_DRIVE` holds as its one line, a trailing `/` aside, WSL2's own
    `/mnt/c` where it is absent, or None where it is anything else: a link, no regular file, over
    256 bytes, no UTF-8, or holding a NUL or whitespace but a space (Unicode's `Zs`), such as a
    tab or any line break.

    Opened without following a link or waiting on a FIFO's writer, and read through that very
    descriptor, so a link swapped in once it is checked reads nothing else; `/proc` is the
    descriptor's own, never `PROC`'s.
    """
    try:
        fd = os.open(HOST_DRIVE, os.O_PATH | os.O_NOFOLLOW)
    except FileNotFoundError:
        return "/mnt/c"
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with open(f"/proc/self/fd/{fd}", "rb") as file:
            line = file.read(257)
        name = line.decode().removesuffix("\n")
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)
    if len(line) > 256 or not name.startswith("/") or any(
            c == "\0" or c.isspace() and unicodedata.category(c) != "Zs" for c in name):
        return None
    return name.rstrip("/") or "/"


def host_readings(source=None, cgroup_file=None, cgroup_root=None, *, slice_dir=None,
                  cpu_dir=None, pressure_window=None, all_limits=False, caller_cpu_limit=False,
                  check=False, priority=False, memory_only=False, shared_memory=False, units=(),
                  task_peers=None, inherit_cpu=False, cpu_peers=tuple):
    """Host and caller-named cgroup readings; an injected snapshot avoids all reads.

    `slice_dir` may be a directory or a callable locating it after injection is checked.
    `cpu_dir` selects a child for CPU readings, the runs' swap and the CPU its scopes building
    ran on and waited for (`_building`); memory and CPU used outside the containing slice still
    read `slice_dir`, so sibling CPU is reclaimable. With `inherit_cpu`, work outside
    `cpu_dir` shares the caller's limits and samples the groups named by `cpu_peers()`; where the
    caller is kept to some processors, `cpu_sets` holds each of those groups' own, none where
    unknown, and each processor's idle share.
    `pressure_window` samples live CPU stalls on the host, slice and caller's cgroup in the
    same sample window before memory is read;
    `all_limits` includes hard memory caps and enclosing groups. For nonpriority checks,
    `cpu_groups` pairs each host, caller and runs ceiling with its group's steady use;
    `caller_cpu_limit` includes this process's affinity and enclosing `cpu.max` ceiling;
    `check` includes this process's affinity and own unified cgroup CPU ceiling, and each
    memory ceiling around it (`_memory_groups`) in place of the unit's and the slice's, which
    would charge a check what runs outside them and read the same use twice;
    `shared_memory` reads, as `check` does, each group a new run shares (with its use), from the
    runs slice for one in its own scope there, one of `units`, or where a PLANNED_RUN or
    PLANNED_HERE starts (`_memory_groups`), and the thread budget there shared with `task_peers`,
    `(index, pid, units)` per other run, as `task_room`;
    `memory_only` skips CPU sampling when the caller has already looked for CPU room;
    `priority` counts lower-weighted siblings' CPU use as this process's own (`_yielding`) in
    the same sample window, so neither CPU nor memory headroom goes stale across a second sleep.
    """
    if source is not None:
        readings = source() if callable(source) else source
        return dict(readings or {})
    injected = _injected()
    if injected is not None:
        if priority and not memory_only:
            def target():
                # Locating the group can itself read live process membership.
                child = cpu_dir() if callable(cpu_dir) else cpu_dir
                if child is None:
                    return slice_dir() if callable(slice_dir) else slice_dir
                return child

            kept = kept_cpu(target)
            if kept is not None:
                return {**injected, "slice_cpu_used": kept}
        return injected
    def locate(sl=slice_dir, cd=cpu_dir, *, read=False):
        start = chain = None
        with (pinned_cgroup(cgroup_file) if shared_memory else nullcontext()) as pinned:
            sl, runs = (sl() if callable(sl) else sl), (cd() if callable(cd) else cd)
            cd = sl if runs is None else runs
            memory = (cgroup_file, cgroup_root, sl, cd, all_limits, check, shared_memory, units)
            if not read:
                return sl, cd, memory
            if shared_memory:    # one start for a planned run's memory and tasks
                start, chain = _start(pinned, cgroup_root, runs, units)
            found = _memory_readings(*memory, start)
        # Unpinned: each pass confirms the memberships it reads afresh.
        room = shared_memory and _task_room(cgroup_file, cgroup_root, start or cd, units,
                                            task_peers, chain)
        return {**found, "task_room": room} if room else found

    if memory_only:
        return locate(read=True)
    slice_dir, cpu_dir, memory = locate()
    background = check and all_limits and not priority
    inherit = not background and (inherit_cpu() if callable(inherit_cpu) else inherit_cpu)
    def placement():
        if inherit and (relative := _usable_cgroup(process_cgroup(cgroup_file=cgroup_file))):
            return cgroup_path(relative, cgroup_root)

    own = placement()
    inherited = inherit and not (own and cpu_dir and own.is_relative_to(cpu_dir))
    if inherited:
        slice_dir = cpu_dir = None
        priority = False
    readings = {} if background or inherited else _cpu_limits(slice_dir, cpu_dir, cgroup_root)
    readings.update(_cpu_usage(cgroup_file, cgroup_root, slice_dir, cpu_dir, priority,
                               pressure_window, background=background, cpu_peers=cpu_peers() if inherited else None))
    if own != (current := placement()):
        # A new destination has no sample. Leave growth to the next ordinary poll.
        readings["cpu_moved"] = True
    if inherited:
        cpu_dir = current
        if not check:
            readings.pop("check_cpu_limit", None)
    # Read memory headroom after CPU sampling so use rising in that wait leaves no room;
    # one validated membership read after sampling drives both locators and the shared walk.
    readings.update(locate(read=True) if shared_memory else _memory_readings(*memory))
    try:
        load = float((PROC / "loadavg").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        load = None
    readings["load"] = load
    readings["slice_cpu_pressure"] = _slice_pressure(cpu_dir, "cpu")
    readings["slice_cpu_stat"] = _slice_cpu_stat(cpu_dir, priority)
    if caller_cpu_limit:
        readings["caller_cpu_limit"] = _caller_cpu_limit(cgroup_file, cgroup_root)
    if check and not background and not inherited:
        readings["check_cpu_limit"] = _check_cpu_limit(cgroup_file, cgroup_root, readings["cpus"])
    return readings


def _cpu_limits(slice_dir, cpu_dir, cgroup_root=None, *, cgroup_file=None, rates=None, identities=None):
    cpus = cpu_count()
    readings = {"cpus": cpus}
    groups = {} if rates is not None else None
    if groups is not None:
        readings["check_cpu_limit"] = _check_cpu_limit(cgroup_file, cgroup_root, cpus, groups)
    try:
        runs = _runs_cpu_groups(slice_dir, cpu_dir, cgroup_root)
        readings["slice_cpu_quota"] = _cpu_path_limit(runs, cpus, groups)
    except (OSError, ValueError, TypeError):
        readings["slice_cpu_quota"] = None
    if groups is not None:
        root = cgroup_path("", cgroup_root)
        groups.setdefault(_cpu_identity(root) or root, (None, set()))[1].add(cpus)
        steady = getattr(rates, "steady", ())
        used = {identity: rates[group] for group, identity in identities.items() if group in steady}
        # Which group sets each ceiling, for a reader confirming that the same one still does.
        readings["cpu_ceilings"] = ceilings = [(identity, limit) for identity, (_, limits)
                                               in groups.items() for limit in limits]
        readings["cpu_groups"] = [(limit, used.get(identity)) for identity, limit in ceilings]
    return readings


def cpu_room_with_usage(slice_dir, cpu_dir, *, room=True):
    """Measure use during the runnable counts (or a 0.75 s window without them) and take the
    limits in force at their end."""
    injected = _injected()
    if injected is not None:
        return (cpu_room() if room else None), injected
    found = None

    def look():
        nonlocal found
        found = cpu_room()

    slice_dir, cpu_dir = slice_dir(), cpu_dir()
    readings = _cpu_usage(None, None, slice_dir, cpu_dir, True,
                          during=look if room else None, delay=0.75)
    readings.update(_cpu_limits(slice_dir, cpu_dir))
    return found, readings


def _cpu_usage(cgroup_file, cgroup_root, slice_dir, cpu_dir, priority, pressure_window=None,
               during=None, background=False, delay=0.1, cpu_peers=None):
    pressure_paths = ()
    if pressure_window is not None:
        pressure_paths = {PROC / "pressure/cpu"}
        if cpu_dir is not None:
            pressure_paths.add(cpu_dir / "cpu.pressure")
        own = process_cgroup(cgroup_file=cgroup_file)
        if own is not None:
            pressure_paths.add(cgroup_path(own, cgroup_root) / "cpu.pressure")
    cpu_used = outside = cpu_pressure = None
    building = shared = (None, None)
    sample_path = background or cpu_peers is not None
    if cpu_dir is not None or sample_path:
        # Sample CPU outside the containing slice, yielding siblings and any live pressure
        # alongside both groups, so nothing goes stale across a second sleep or before memory.
        whole = cgroup_path("", cgroup_root)
        lower = layout = None
        if priority:
            lower, layout = _priority_layout(cgroup_file, whole, slice_dir, cpu_dir)
        paths = lower
        if layout is not None:
            identities, idle, chosen = layout[:3]
            siblings = (*(idle or ()), *chosen)
            paths = lower | dict.fromkeys(siblings, whole)
            scopes = lower
        else:
            siblings = ()
            observed = {} if priority else None
            scopes = (_building(cpu_dir, observed) if cpu_dir != slice_dir else None) or []
            identities = {} if priority else None
        if sample_path:
            # A group made again before its first read is measured as the one it now is.
            walked, identities = _cpu_identities(cgroup_file, cgroup_root, slice_dir, cpu_dir), {}
        stalls = [scope / "cpu.pressure" for scope in scopes]
        targets = [*dict.fromkeys((
            *(path for path in (cpu_dir, slice_dir, whole) if path is not None),
            *(walked if sample_path else ()), *(lower or ()), *scopes, *stalls, *siblings))]
        if cpu_peers is not None:
            root = Path(os.path.realpath(whole))
            peers = {Path(os.path.realpath(path)) for path in cpu_peers}
            peers = {whole / p.relative_to(root) for p in peers if p.is_relative_to(root)}
            targets.extend(peers - set(targets))
            ticks = _cpu_ticks()
        if during is not None:
            rates, _ = _sample_cpu(targets, identities=identities, paths=paths, during=during)
        elif pressure_window is not None:
            rates, cpu_pressure = _sample_cpu(targets, pressure_paths, pressure_window, identities, paths)
        else:
            try:
                rates = _cpu_rates(targets, delay, identities, paths)
            except (OSError, ValueError, OverflowError):
                rates = {}
        # A sum missing a scope it holds is no sum: the one left out may be the one waiting.
        if scopes and all(path in rates for path in (*scopes, *stalls)):
            building = (_combine_rates(rates, scopes), _combine_rates(rates, stalls))
        same_layout = False
        if layout is not None:
            _, final = _priority_layout(cgroup_file, whole, slice_dir, cpu_dir)
            # Only the shared budget needs every counter to be steady.
            steady = getattr(rates, "steady", set())
            same_layout = idle is not None and layout == final and steady.issuperset(targets)
            if final is not None and not same_layout:
                # Only a confirmed promotion cancels a deduction, even across a rename.
                top = {identity for weight, identity in final[-1].values() if weight >= CPU_WEIGHT_MAX}
                lower = [scope for scope in lower if identities[scope] not in top]
        cpu_used = (_kept_from_rates(rates, cpu_dir, lower)
                    if lower is not None else rates.get(cpu_dir))
        if same_layout:
            kept = cpu_used
            if chosen:
                # The runs' own deduction stops at zero, even when their counters disagree.
                kept = (_combine_rates(rates, (cpu_dir, *chosen), lower) if cpu_used
                        else _combine_rates(rates, chosen))
            shared = kept, _combine_rates(rates, (slice_dir,), (cpu_dir, *siblings), clamp=True)
        # Before its first launch a child has no cgroup and holds no CPU.
        if (cpu_dir != slice_dir and slice_dir is not None and slice_dir.is_dir()
                and not cpu_dir.exists()):
            cpu_used = 0.0
        shared_dir = slice_dir if slice_dir is not None else cpu_dir
        if rates.get(shared_dir) is not None and whole in rates:
            outside = _combine_rates(rates, (whole,), (shared_dir,), clamp=True)
    elif pressure_window is not None:
        cpu_pressure = _cpu_pressure(pressure_paths, pressure_window)
    elif during is not None:
        during()
    readings = {"slice_cpu_used": cpu_used, "outside_cpu_used": outside}
    if cpu_peers is not None:
        groups, masks, cpus = {}, {}, cpu_count()
        limit = _cpu_path_limit(_check_cpu_groups(cgroup_file, cgroup_root), cpus, groups, masks)
        steady = getattr(rates, "steady", ())
        sampled = walked | identities
        used = {path: rates[path] for path, key in sampled.items() if path in steady and key == _cpu_identity(path)}
        readings["holder_usage"] = {os.path.realpath(path): rate for path, rate in used.items()}
        if list(groups) != [sampled[group] or group for group in walked]:
            readings["cpu_moved"] = True
        readings.update(slice_cpu_used=used.get(whole), slice_cpu_quota=None)
        readings["inherited_cpu"] = limits = []
        for group in reversed(walked):
            caps = groups.get(sampled[group] or group, (None, ()))[1]
            cap = min(cpus, *caps) if caps else (cpus if group == whole else None)
            limits.append((os.path.realpath(group), cap, used.get(group)))
        if (mask := _affinity_mask()) and len(mask) < cpus:
            masks.setdefault(mask, next(reversed(walked), None))
            limit = min(limit or cpus, len(mask))
        after = _cpu_ticks() if masks and ticks else {}
        for mask, group in masks.items():
            busy = _mask_busy(ticks, after, mask, used.get(group))
            limits.append((group and os.path.realpath(group), len(mask), busy))
        if allowed := masks and frozenset.intersection(*masks):
            # Every holder asked about is named, so one that is not took its turns since.
            sets = dict.fromkeys(map(os.path.realpath, cpu_peers), frozenset())
            sets |= {os.path.realpath(path): _effective_cpus(path, whole, cpus, sampled[path])
                     for path in peers & used.keys()}
            sets[limits[0][0]] = allowed
            idle = {cpu: 1 - busy for cpu in frozenset().union(*sets.values())
                    if (busy := _mask_busy(ticks, after, (cpu,), None)) is not None}
            if allowed <= idle.keys():
                readings["cpu_sets"] = {path: mask if mask <= idle.keys() else frozenset()
                                        for path, mask in sets.items()}, idle
        readings.update(cpus=cpus, check_cpu_limit=limit)
    if background:
        readings.update(_cpu_limits(slice_dir, cpu_dir, cgroup_root, cgroup_file=cgroup_file,
                                    rates=rates, identities=walked | identities))
    if priority:
        readings["kept_cpu"], readings["seats_cpu_used"] = shared
    # What the runs building ran on a CPU, and stood still waiting for one, in cores.
    readings["building_cpu_used"], readings["building_cpu_waited"] = building
    if pressure_window is not None:
        readings["cpu_pressure"] = cpu_pressure
    return readings


def _memory_readings(cgroup_file, cgroup_root, slice_dir, cpu_dir, all_limits, check, shared,
                     run_units, planned=None):
    meminfo = {}
    try:
        for line in (PROC / "meminfo").read_text().splitlines():
            key, _, value = line.partition(":")
            fields = value.split()
            if fields:
                meminfo[key] = float(fields[0]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    check = check or shared    # admission's shared levels stand in for the unit's, as a check's do
    limits = [] if check else _unit_memory_limits(cgroup_file, cgroup_root, all_limits=all_limits)
    caps = [] if check else _unit_memory_limits(cgroup_file, cgroup_root, hard=True)
    readings = {"free_mb": meminfo.get("MemAvailable"), "mem_total_mb": meminfo.get("MemTotal"),
                "unit_limits": limits,
                "unit_memory_max_headroom_mb": min((cap - used for used, cap, *_ in caps),
                                                   default=None),
                "unit_memory_max_mb": min((cap for _, cap, *_ in caps), default=None),
                "slice_memory_pressure": None if planned else _slice_pressure(slice_dir, "memory")}
    if limits:
        used, high, raw, name, swap = limits[0]
        readings["unit_memory_swap_mb"] = swap
        readings["unit_memory_current_mb"] = used
        readings["unit_memory_high_mb"] = high
        readings["unit_memory_raw_mb"] = raw
        readings["unit_memory_name"] = name
    start = groups = runs_swap = None
    try:
        if check:
            groups, units, start, pressure, runs_swap = _memory_groups(
                cgroup_file, cgroup_root, runs=cpu_dir and Path(cpu_dir), run_units=run_units,
                planned=planned, slice_dir=slice_dir)
        mem = None if groups is not None else _slice_memory(slice_dir)
    except Exception:
        groups = mem = None
    if shared and start:    # groups a new run shares; ak's slice, else the first, owns runs' swap
        readings["unit_limits"] = [unit[3] for unit in units]
        groups = [(str(group), ceiling - used, ceiling, *rest)    # and what a wait names of each
                  for *_, group, (used, ceiling, *rest) in units]
        mem = next(((used, ceiling, swap) for *_, group, (used, ceiling, _, _, swap) in units
                    if group == slice_dir), None)
        if planned:
            readings["slice_memory_pressure"] = pressure
        elif not (slice_dir and start.is_relative_to(slice_dir)):    # pressure it does not share
            readings["slice_memory_pressure"] = None
        cpu_dir = cpu_dir if mem or units and not units[0][0] else None
    if cpu_dir in (None, slice_dir):
        runs_swap = None
    elif not planned or not planned.is_relative_to(cpu_dir):
        runs_swap = _swap_mb(cpu_dir)
    readings["runs_memory_swap_mb"] = runs_swap
    if mem is not None:
        (readings["slice_memory_used_mb"], readings["slice_memory_high_mb"],
         readings["slice_memory_swap_mb"]) = mem
    else:
        readings["slice_memory_used_mb"] = readings["slice_memory_high_mb"] = None
    if check:
        readings["memory_groups"] = groups
    return readings


def _task_count(dir_fd, name):
    """A pids counter or finite ceiling under `dir_fd` as the kernel writes it, else None."""
    text = _read_cgroup_file(dir_fd, name, 21) or ""
    return int(text) if re.fullmatch(r"[0-9]{1,20}\n?", text) and int(text) < 2 ** 64 else None


def _task_room(cgroup_file, cgroup_root, runs, run_units, peers, chain=None):
    """(the fewest tasks any pids.max of the runs slice `runs` or an ancestor leaves, the tasks of
    this process's unit directly in it, one of `run_units`, and (tasks, [indices]) per other unit
    there holding `peers` (index, pid, units) named in their units), or None without all three,
    except at a full or exceeded ceiling where no peer is needed.  A planned run (`_start`) has no
    unit or task in `runs` yet, needs no peer, only its `chain`."""
    root, planned = cgroup_path("", cgroup_root), run_units in (PLANNED_RUN, PLANNED_HERE)
    try:
        prefix = "/".join(("", *(parts := Path(runs).relative_to(root).parts), ""))
    except (TypeError, ValueError):
        return None
    if not (chain if planned else peers is not None and run_units and parts):
        return None
    # Without peers only an exhausted shared ceiling can hold; skip membership reads when none is full.
    if not planned and not peers and not any(
            (cap := _task_count(fd, "pids.max")) is not None
            and (now := _task_count(fd, "pids.current")) is not None and cap <= now
            for _, fd, _ in _cpu_path(root, parts)):
        return None

    def unit(relative):
        """The unit in the runs slice holding `relative`, and what lies below it."""
        relative = _usable_cgroup(relative) or ""
        return (relative[len(prefix):] if relative.startswith(prefix) else "").partition("/")[::2]

    def running(pid):
        """Whether `pid`'s leader or another of its threads runs: a zombie keeps its membership
        until reaped, and a leader gone by pthread_exit is one while the rest run."""
        task, live = PROC / str(pid) / "task", lambda info: info is not None and not info.exited
        try:
            return live(proc_stat(pid, PROC)) or any(live(proc_stat(tid, task))
                                                     for tid in os.listdir(task))
        except OSError:
            return False

    def holders():
        """This process's unit (None for a planned run, which has none yet), then (unit, index) for
        each running peer in another, or None."""
        own, below = (None, "") if planned else unit(process_cgroup(cgroup_file=cgroup_file))
        return None if below or not planned and own not in run_units else (own, [
            (name, index) for index, pid, units in (peers or ())
            if (name := unit(process_cgroup(pid))[0]) in units and name != own and running(pid)])

    def walk(names, confirm=None):
        """(the fewest tasks a pids.max from the root to `runs` leaves, each group's identity there
        by depth, and `names`' (identity, tasks) directly under `runs`), counts from `confirm`."""
        left, found = [], {}
        for level, (_, fd, _) in enumerate(_cpu_path(root, parts)):
            found[level] = _cpu_identity(None, fd)
            pair = [None] if confirm else [_task_count(fd, n) for n in ("pids.max", "pids.current")]
            left += [] if None in pair else [pair[0] - pair[1]]
            for name in names if level == len(parts) else ():
                with _cpu_child(fd, name) as child:
                    if child is not None and (tasks := confirm.get(name, (0, 0))[1] if confirm
                                              else _task_count(child, "pids.current")):
                        found[name] = _cpu_identity(None, child), tasks
        return min(left, default=None), found

    # The path and units read alike around the headroom, placings alike before, between and after,
    # then retraced through no link to each unit still where it was counted: a group made again or
    # moved, a count traded at equal headroom, a holder come or gone or the controller moved passes
    # again, three times at most, so two runs ending together leave the rest measured. A planned
    # run's path is still the chain its memory was read on after them, so both describe one place.
    for _ in range(3):
        if not (held := holders()):
            return None
        found = walk(names := dict.fromkeys([held[0], *dict(held[1])][planned:]))[1]
        if ((len(parts) if planned else held[0]) in found and holders() == held
                and (sample := walk(names))[1] == found
                and holders() == held and walk(names, confirm=found)[1] == found
                and (not planned or _chain(root, runs) == chain)):
            headroom = sample[0]
            rows = {}
            for name, index in held[1]:
                if name in found:
                    rows.setdefault(name, (found[name][1], []))[1].append(index)
            if headroom is not None and (rows or planned or headroom <= 0):
                return headroom, 0 if planned else found[held[0]][1], [*rows.values()]
            return None
    return None


def memory_events(path):
    """A cgroup directory's memory.events counters by name, below it included; none where
    it cannot be read."""
    try:
        text = (Path(path) / "memory.events").read_text()
    except OSError:
        return {}
    return {key: int(value) for key, value in (line.split(" ", 1) for line in text.splitlines()
                                               if " " in line) if value.strip().isdigit()}


def _oom_kill_count(cgroup):
    """How many processes the kernel OOM-killed in that cgroup, or 0 if it cannot be read.

    A removed or unreadable cgroup has no count.
    """
    return memory_events(cgroup_path(cgroup)).get("oom_kill", 0) if cgroup else 0


def memory_caps(group):
    """The group's memory and swap limits as written, including an unbounded 'max'."""
    return {name: (group / name).read_text() for name in ("memory.max", "memory.swap.max")}


def memory_capped():
    """Whether this process's own cgroup, whose kills `_oom_kill_count` reads, has a memory cap."""
    group = process_cgroup()
    return bool(group) and _read_number(cgroup_path(group) / "memory.max") is not None


def _scope_readings(scope_dir):
    """(live processes, resident bytes) from a scope's cgroup files, or None.

    `cgroup.procs` names every live process the kernel still holds there, one
    pid a line; `memory.current` is their resident bytes.  Either file missing
    or unreadable is no reading, never a zero.
    """
    try:
        procs = (Path(scope_dir) / "cgroup.procs").read_text().split()
        mem = (Path(scope_dir) / "memory.current").read_text().strip()
    except OSError:
        return None
    try:
        return len([line for line in procs if line.strip().isdigit()]), int(mem)
    except (ValueError, TypeError):
        return None


def freezer(group):
    """The file of the cgroup at the directory `group` that reads `1` where it is frozen, and that
    writing `1` freezes and `0` thaws."""
    return Path(group) / "cgroup.freeze"


def frozen_cgroup(pid):
    """The cgroup freezing that process, or None: its own, or any one above it.

    Reads only files, so a frozen process need not answer a command.
    """
    relative = process_cgroup(pid)
    if relative is None:
        return None
    parts = [part for part in relative.split("/") if part]
    for depth in range(len(parts), -1, -1):
        held = freezer(cgroup_path().joinpath(*parts[:depth]))
        try:
            if held.read_text().strip() == "1":
                return str(held.parent)
        except OSError:
            continue
    return None
