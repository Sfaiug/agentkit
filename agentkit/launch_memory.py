"""The run loop launches one worker at a time and owns history.Sampler in another thread.
They share one immutable observation. A fork inherits the memory, but owns no launch yet.
"""

from contextlib import suppress
import json
import os
from pathlib import Path
import re
import stat
import time
from typing import NamedTuple

from . import config, host, record


class Identity(NamedTuple):
    run_dir: Path
    pid: int
    boot: str
    ticks: int
    step: str
    slot_started_at: float
    step_at: float
    unit: Path
    unit_inode: int

    def measure(self):
        mb = host.held_mb(self.unit, swap=True)
        if record.finite_number(mb) and mb > 0 and identity(self.run_dir.name, self.pid) == self:
            return mb

    def stamp(self, launched):
        # The stamp names no step. One from before step_at is the previous step's worker.
        if stat.S_ISREG(launched.st_mode) and launched.st_mtime >= max(self.slot_started_at, self.step_at):
            return launched.st_ino, launched.st_mtime_ns


class Observation(NamedTuple):
    identity: Identity
    stamp: tuple[int, int]
    mb: float
    first: bool


_current = None
_last_attempt = None, None, None


def snapshot():
    current = _current
    if current and current.identity.pid == os.getpid():
        return current


def _receipt(run_dir):
    return json.loads(host._read_regular(run_dir / "run.json", None, os.O_NOFOLLOW, "utf-8") or "{}")


def identity(run_id, pid, state=None):
    # Here because these import history, which samples the same unit.
    from . import gate, orch, turns
    run_dir = config.RUNS / run_id
    if state is None:
        state = _receipt(run_dir)
    step, slot, since = state.get("step"), state.get("slot_started_at"), state.get("step_at")
    if (state.get("run_id") != run_id or state.get("pid") != pid
            or step not in ("executor", "reviewer") or gate.slot_place(state) != "holding"
            or not record.finite_number(slot) or not record.finite_number(since)):
        return None
    birth, saved = host.process_identity(pid), state["process_identity"]
    if any(saved[key] != birth[key] for key in ("boot", "ticks")):
        return None
    unit = host.cgroup_path(host.process_cgroup(pid))
    if (unit.parent != orch.run_slice_cgroup() or unit.name not in turns._scope_units(state["scope"])
            or not re.fullmatch(rf"agentkit-run-{re.escape(run_id)}(-\d+)?\.(scope|service)", unit.name)):
        return None
    info = unit.lstat()
    if stat.S_ISDIR(info.st_mode):
        return Identity(run_dir, pid, birth["boot"], birth["ticks"], step, slot, since, unit, info.st_ino)


def _baseline(path, role):
    global _last_attempt
    run_dir, pid = path.parent, os.getpid()
    # Count even an unmeasurable launch. If its receipt is unreadable, its time can still
    # place it in the next attempt's slot after a lost stamp.
    previous, prior_slot, at = _last_attempt
    key, now = (run_dir, pid), time.time()
    _last_attempt = key, None, now
    prior = None
    with suppress(FileNotFoundError):
        prior = path.lstat()
    state = _receipt(run_dir)
    slot = state.get("slot_started_at")
    mb = None
    if role is not None and state.get("step") == role and run_dir.parent == config.RUNS:
        with suppress(Exception):
            owner = identity(run_dir.name, pid, state)
            if owner and max(slot, owner.step_at) <= now:
                mb = owner.measure()
    # A measured launch already confirmed its slot. A single stale receipt on any
    # other attempt mustn't make the next worker look like the first.
    if record.finite_number(slot) and (mb or _receipt(run_dir).get("slot_started_at") == slot):
        _last_attempt = key, slot, now
    if not mb:
        return None
    first = previous != key or (prior_slot != slot if prior_slot is not None else at < slot)
    if prior and stat.S_ISREG(prior.st_mode) and prior.st_mtime >= slot:
        first = False
    return owner, mb, first


def launch(run_dir, role):
    """Touch the usual stamp only after measuring, so admission gets its full startup window."""
    global _current
    _current = None
    if not run_dir:
        return
    from . import worker
    path = Path(run_dir, worker.LAUNCHED)
    baseline = None
    with suppress(Exception):
        baseline = _baseline(path, role)
    path.touch()
    if baseline:
        owner, mb, first = baseline
        with suppress(Exception):
            if launched := owner.stamp(path.lstat()):
                _current = Observation(owner, launched, mb, first)
