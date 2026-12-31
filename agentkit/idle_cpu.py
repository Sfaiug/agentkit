"""CPU available to an idle sibling of the runs slice."""

from contextlib import ExitStack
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


def _full_affinity():
    affinity = host._affinity_mask()
    if not affinity or len(affinity) != os.cpu_count():
        raise ValueError
    return affinity


def _limits(root, affinity, ceilings):
    limits = {}
    for path, (_, mask, cap) in ceilings.items():
        if mask is not None:
            count = host._parse_cpuset_effective(mask, ranges := [])
            if count != len(affinity) or affinity != {cpu for span in ranges for cpu in span}:
                raise ValueError
        if cap is not None:
            limits[path] = cap
    limits[root] = min(len(affinity), limits.get(root, len(affinity)))
    return limits


def measure(runs, group, *, cgroup_file=None):
    """Spare cores and raw cores used by runs over one interval, or None if unknown."""
    try:
        root = host.cgroup_path().absolute()
        runs, group = Path(runs).absolute(), Path(group).absolute()
        caller = _caller(root, cgroup_file)
        affinity = _full_affinity()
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
                        and _full_affinity() == affinity)

            def ceilings():
                return {path: host._cpu_ceiling_files(fd) for path, fd in directories.items()}

            before = ceilings()
            limits = _limits(root, affinity, before)
            if not still_here():
                return None
            targets = dict.fromkeys((*limits, runs, group), root)
            rates = host._cpu_rates(targets, identities=identities, paths=targets)
            if not rates.steady.issuperset(targets) or not still_here():
                return None
            if ceilings() != before or not still_here():
                return None
            spare = min(limit - rates[path] for path, limit in limits.items())
            return max(0.0, spare), rates[runs]
    except (OSError, ValueError, TypeError, ArithmeticError):
        return None
