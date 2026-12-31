"""CPU available to an idle sibling of the runs slice."""

from contextlib import ExitStack
import math
import os
from pathlib import Path

from . import host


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


def _processors():
    """The processors this process may use, and how many the host has."""
    affinity, cpus = host._affinity_mask(), os.cpu_count()
    if not affinity or len(affinity) > cpus:
        raise ValueError
    return affinity, cpus


def _limits(root, processors, ceilings):
    """Each capped group's cores, and the processors that affinity and every cpuset allow."""
    limits, (allowed, cpus) = {}, processors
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
    return limits, allowed


def measure(runs, group, *, cgroup_file=None):
    """Spare cores and raw cores used by runs over one interval, or None if unknown."""
    try:
        root = host.cgroup_path().absolute()
        runs, group = Path(runs).absolute(), Path(group).absolute()
        caller = _caller(root, cgroup_file)
        processors = _processors()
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
                        and _processors() == processors)

            def ceilings():
                return {path: host._cpu_ceiling_files(fd) for path, fd in directories.items()}

            before = ceilings()
            limits, allowed = _limits(root, processors, before)
            if not still_here():
                return None
            # With every processor allowed, the root group's own use already says what is idle.
            restricted = len(allowed) < processors[1]
            ticks = host._exact_cpu_ticks(allowed) if restricted else None
            targets = dict.fromkeys((*limits, runs, group), root)
            rates = host._cpu_rates(targets, identities=identities, paths=targets)
            idle = host._idle_cores(ticks, host._exact_cpu_ticks(allowed)) if restricted else math.inf
            if not rates.steady.issuperset(targets) or not still_here():
                return None
            if ceilings() != before or not still_here():
                return None
            spare = min(idle, *(limit - rates[path] for path, limit in limits.items()))
            return max(0.0, spare), rates[runs]
    except (OSError, ValueError, TypeError, ArithmeticError):
        return None
