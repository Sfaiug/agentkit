"""CPU available to an idle sibling of the runs slice."""

from contextlib import ExitStack
from fractions import Fraction
import os
from pathlib import Path

from . import host

_U64_LIMIT = 1 << 64


def _walk(root, caller, group):
    """Visit shared ancestors once, taking the idle child from the same parent."""
    for path, fd, _ in host._cpu_path(root, caller.relative_to(root).parts):
        yield path, fd
        if path == group.parent:
            with host._cpu_child(fd, group.name) as child:
                if child is None or host._read_cgroup_file(child, "cpu.idle") not in ("1", "1\n"):
                    raise ValueError
                yield group, child


def _caller(root, cgroup_file):
    # A decision may have pinned membership. We need live membership at both ends.
    text = host._cgroup_text(cgroup_file=cgroup_file)
    row, = (line for line in (text or "").split("\n") if line.startswith("0::"))
    relative = host._usable_cgroup(row[3:])
    if not relative:
        raise ValueError
    return root / relative[1:]


def _affinity(cpus):
    affinity = host._affinity_mask()
    if (not affinity or len(affinity) > cpus
            or any(type(cpu) is not int or cpu < 0 for cpu in affinity)):
        raise ValueError
    return affinity


def _limits(root, cpus, affinity, ceilings):
    limits, allowed = {}, set(affinity)
    for path, (_, mask, cap) in ceilings.items():
        if mask is not None:
            count = host._parse_cpuset_effective(mask, ranges := [])
            if count is None or count > cpus:
                raise ValueError
            allowed &= {cpu for span in ranges for cpu in span}
        if cap is not None:
            limits[path] = cap
    if not allowed:
        raise ValueError
    limits[root] = min(cpus, limits.get(root, cpus))
    return limits, frozenset(allowed)


def _cpu_ticks(allowed):
    """Per-field `/proc/stat` counters for `allowed` CPUs; rejects missing, short, duplicate or bad rows."""
    text = (Path(host.PROC) / "stat").read_text()
    if "\0" in text:
        raise ValueError
    ticks = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields or not fields[0].startswith("cpu"):
            continue
        suffix = fields[0][3:]
        if not suffix or not (suffix.isascii() and suffix.isdigit()):
            continue
        cpu = int(suffix)
        if cpu not in allowed:
            continue
        if (cpu in ticks or line[0].isspace() or suffix != str(cpu) or len(fields) < 9
                or not all(part.isascii() and part.isdigit() for part in fields[1:])):
            raise ValueError
        values = tuple(int(part) for part in fields[1:])
        if any(value >= _U64_LIMIT for value in values):
            raise ValueError
        ticks[cpu] = values
    if ticks.keys() != allowed:
        raise ValueError
    return ticks


def _idle_on_allowed(before, after, allowed):
    """Idle cores on `allowed` over one interval, excluding guest fields already in user/nice."""
    idle = Fraction(0)
    for cpu in allowed:
        start, end = before[cpu], after[cpu]
        if len(start) != len(end):
            raise ValueError
        # Compare individual counters before summing so opposite moves cannot hide a reset.
        deltas = [now - prev for prev, now in zip(start, end)]
        if any(delta < 0 for delta in deltas):
            raise ValueError
        total = sum(deltas[:8])
        if total <= 0:
            raise ValueError
        idle += Fraction(deltas[3] + deltas[4], total)    # idle + iowait, matching host._cpu_ticks
    return float(idle)


def measure(runs, group, *, cgroup_file=None):
    """Spare cores and raw cores used by runs over one interval, or None if unknown."""
    try:
        cpus = os.cpu_count()
        if type(cpus) is not int or cpus <= 0:
            return None
        root = host.cgroup_path().absolute()
        runs, group = Path(runs).absolute(), Path(group).absolute()
        caller = _caller(root, cgroup_file)
        affinity = _affinity(cpus)
        if (caller.parent != runs or group.parent != runs.parent or group == runs
                or group.name == ".." or runs == root):
            return None

        # A replacement can reuse even the same inode unless we hold the original open.
        with ExitStack() as held:
            directories = {}
            for path, fd in _walk(root, caller, group):
                directories[path] = os.dup(fd)
                held.callback(os.close, directories[path])
            identities = {path: host._cpu_identity(path, fd) for path, fd in directories.items()}
            if caller not in identities or group not in identities or None in identities.values():
                return None

            def still_here():
                current = {path: host._cpu_identity(path, fd) for path, fd in _walk(root, caller, group)}
                return (current == identities and _caller(root, cgroup_file) == caller
                        and os.cpu_count() == cpus and _affinity(cpus) == affinity)

            def ceilings():
                return {path: host._cpu_ceiling_files(fd) for path, fd in directories.items()}

            before = ceilings()
            limits, allowed = _limits(root, cpus, affinity, before)
            if not still_here():
                return None
            restricted = len(allowed) < cpus
            ticks_before = _cpu_ticks(allowed) if restricted else None
            targets = dict.fromkeys((*limits, runs, group), root)
            rates = host._cpu_rates(targets, identities=identities, paths=targets)
            ticks_after = _cpu_ticks(allowed) if restricted else None
            if not rates.steady.issuperset(targets) or not still_here():
                return None
            if ceilings() != before or not still_here():
                return None
            spare = min(limit - rates[path] for path, limit in limits.items())
            if restricted:
                spare = min(spare, _idle_on_allowed(ticks_before, ticks_after, allowed))
            return max(0.0, spare), rates[runs]
    except (OSError, ValueError, TypeError, ArithmeticError):
        return None
