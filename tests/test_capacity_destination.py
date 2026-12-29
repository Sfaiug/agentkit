"""Where a planned run starts: the memory ceilings and thread budget a seat reads there for it."""

from functools import partial
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import host  # noqa: E402

MB = 1024 ** 2
FILES = {"high": "memory.high", "max": "memory.max", "used": "memory.current",
         "tasks": "pids.current", "tasks_max": "pids.max"}


class CapacityDestination(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="destination-")))
        self.cg, self.proc = self.root / "cg", self.root / "proc"
        self.parent = self.cg / "agentkit.slice"
        self.runs = self.parent / "agentkit-runs.slice"
        self.seat = self.parent / "agentkit-seats.slice/acme.scope"
        self.enterContext(patch.object(host, "PROC", self.proc))
        self.enterContext(patch.dict(os.environ, AK_HOST_READINGS=""))
        self.set(self.runs, high=8000, used=1000, tasks=10, tasks_max=100)
        self.set(self.seat, high=2000, used=1900, tasks=3, tasks_max=5)
        self.set(self.parent, tasks=30, tasks_max=200)
        self.join(None, self.seat)
        self.peers = []

    def set(self, group, **values):
        group.mkdir(parents=True, exist_ok=True)
        for key, value in values.items():
            (group / FILES[key]).write_text(f"{value if 'tasks' in key else value * MB}\n")

    def join(self, pid, group, state="S"):
        """Place `pid` (this process for None) in `group`, its one thread in `state`."""
        (path := self.proc / str(pid or "self")).mkdir(parents=True, exist_ok=True)
        (path / "stat").write_text(f"{pid} (run) {state}" + " 1" * 19)
        (path / "cgroup").write_text(f"0::{Path('/', group.relative_to(self.cg)).as_posix()}\n")

    def readings(self, units, **modes):
        return host.host_readings(**{
            "cgroup_file": self.proc / "self/cgroup", "cgroup_root": self.cg, "slice_dir": self.parent,
            "cpu_dir": self.runs, "shared_memory": True, "memory_only": True, "units": units,
            "task_peers": self.peers, **modes})

    def read(self, units, **modes):
        """(each memory group a run started for `units` shares, as (group, free, ceiling), its task_room)."""
        found = self.readings(units, **modes)
        groups = [(Path(group), free, ceiling) for group, free, ceiling, *_ in found["memory_groups"] or ()]
        return groups, found.get("task_room")

    def test_swap_reader_can_distinguish_zero_from_missing(self):
        counter = self.runs / "memory.swap.current"
        for value, expected in ((None, None), ("max", None), ("bad", None), ("0", 0), (str(3 * MB), 3)):
            with self.subTest(value=value):
                if value is not None:
                    counter.write_text(value + "\n")
                self.assertEqual(host._swap_mb(self.runs), expected or 0)
                self.assertEqual(host._swap_mb(self.runs, missing=None), expected)

    def test_a_seat_reads_the_runs_slice_for_a_run_planned_there(self):
        # Before: a seat read its own ceiling, which hides the runs slice's room, and no budget at all.
        self.assertEqual(self.read(()), ([(self.seat, 100, 2000)], None))
        self.assertEqual(self.read(host.PLANNED_RUN), ([(self.runs, 7000, 8000)], (90, 0, [])))
        self.assertEqual(self.read(host.PLANNED_RUN, cpu_dir=str(self.runs)), self.read(host.PLANNED_RUN))
        self.set(self.runs, high=2000, used=1900, tasks_max=12)     # reversed: the runs slice is tighter
        self.set(self.seat, high=8000, used=1000, tasks_max=100)
        self.assertEqual(self.read(()), ([(self.seat, 7000, 8000)], None))
        self.assertEqual(self.read(host.PLANNED_RUN), ([(self.runs, 100, 2000)], (2, 0, [])))

    def test_a_run_planned_here_or_without_a_direct_runs_slice_stays_local(self):
        here = ([(self.seat, 100, 2000)], (2, 0, []))
        self.assertEqual(self.read(host.PLANNED_HERE), here)
        self.set(outside := self.root / "outside.slice", high=9000, used=0, tasks=0, tasks_max=900)
        for runs in (None, lambda: None, self.cg / ".." / outside.name):     # none named, or outside
            self.assertEqual(self.read(host.PLANNED_RUN, cpu_dir=runs), here, runs)
        for units in (host.PLANNED_RUN, host.PLANNED_HERE):     # a check's own memory, as before
            self.assertEqual(self.read(units, shared_memory=False, check=True), (here[0], None))
        elsewhere = shutil.move(self.runs, self.cg / "elsewhere.slice")
        self.assertEqual(self.read(host.PLANNED_RUN), here)     # no runs slice yet
        self.runs.symlink_to(elsewhere)
        self.assertEqual(self.read(host.PLANNED_RUN), here)     # a link is no direct runs slice
        self.runs.unlink()
        shutil.move(elsewhere, self.runs)
        self.assertEqual(self.read(host.PLANNED_RUN), ([(self.runs, 7000, 8000)], (90, 0, [])))
        (seats := self.seat.parent).rename(moved := self.cg / "seats")
        seats.symlink_to(moved)
        self.assertEqual(self.read(host.PLANNED_HERE)[1], None)     # counted through a link: none

    def test_every_ceiling_on_the_path_to_the_start_bounds_it(self):
        self.set(self.parent, high=9000, max=3000, used=2950, tasks_max=35)
        parent = [(self.parent, 6050, 9000), (self.parent, 50, 3000)]
        self.assertEqual(self.read(host.PLANNED_RUN), ([(self.runs, 7000, 8000), *parent], (5, 0, [])))
        self.assertEqual(self.read(host.PLANNED_HERE), ([*parent, (self.seat, 100, 2000)], (2, 0, [])))
        for group in (self.runs, self.parent, self.seat):     # no known ceiling: no budget made up
            self.set(group, tasks_max="max")
        self.assertEqual(self.read(host.PLANNED_RUN), ([(self.runs, 7000, 8000), *parent], None))
        self.assertEqual(self.read(host.PLANNED_HERE)[1], None)

    def test_live_peers_in_units_directly_at_the_start_share_its_budget(self):
        s1, s2, land = (self.runs / f"agentkit-{name}.scope" for name in ("run-s1", "run-s2", "land-acme"))
        for index, (unit, state) in enumerate(((s1, "S"), (s1, "S"), (s2, "Z"), (self.seat, "S"))):
            self.join(pid := 1000 + index, unit, state)     # a zombie keeps its membership
            self.peers.append((index, pid, (unit.name,)))
        self.set(s1, tasks=48)
        self.set(s2, tasks=1)
        self.set(land, tasks=20, high=500, used=100)     # no peer's
        self.set(self.runs, tasks=79)
        self.assertEqual(self.read(())[1], None)
        self.assertEqual(self.read(host.PLANNED_RUN)[1], (21, 0, [(48, [0, 1])]))
        self.assertEqual(self.read(host.PLANNED_HERE)[1], (2, 0, []))
        self.join(None, land)     # a live run's own unit, its runs slice named as text
        self.assertEqual(self.read((land.name,), cpu_dir=str(self.runs))[1], (21, 20, [(48, [0, 1])]))
        checked = self.read((land.name,), check=True, shared_memory=False)     # as before: its slice's
        self.assertEqual(checked, ([(self.runs, 7000, 8000)], None))
        self.join(None, self.cg)     # here is the root itself, each group below it a unit there
        self.set(self.cg, tasks=79, tasks_max=100)
        self.peers[:] = [(0, 1000, (self.parent.name,))]
        self.assertEqual(self.read(host.PLANNED_HERE)[1], (21, 0, [(30, [0])]))

    def test_memory_and_tasks_come_from_one_start(self):
        read, lab = host._memory_readings, self.parent / "agentkit-seats.slice/lab.scope"
        self.set(lab, high=6000, used=1000, tasks=1, tasks_max=9)

        def remade():
            shutil.rmtree(self.runs)
            self.set(self.runs, high=2000, used=1900, tasks=16, tasks_max=20)
        for units, change, want in (     # once the memory is read: the seat moved, the slice gone or new
                (host.PLANNED_HERE, lambda: self.join(None, lab), ([(self.seat, 100, 2000)], (2, 0, []))),
                (host.PLANNED_RUN, lambda: shutil.rmtree(self.runs), ([(self.runs, 7000, 8000)], None)),
                (host.PLANNED_RUN, remade, ([(self.runs, 7000, 8000)], None))):
            self.join(None, self.seat)
            self.set(self.runs, high=8000, used=1000, tasks=10, tasks_max=100)
            with patch.object(host, "_memory_readings", lambda *args: (read(*args), change())[0]):
                self.assertEqual(self.read(units), want)
        number, local = host._read_number, self.cg / "app.slice/acme.scope"     # beside ak's slice
        self.set(self.parent, high=9000, used=1000)
        (self.parent / "memory.pressure").write_text("some avg10=40.00 avg60=40.00 avg300=0.00 total=1\n")

        def remake(group, high=2000, cached=0):     # made again, `cached` MiB of it file cache
            group.rename(group.with_name(f"old-{high}.slice"))
            self.set(group, high=high, used=1900, tasks=16, tasks_max=20)
            (group / "memory.stat").write_text(f"active_file {cached * MB}\n")
            (group / "memory.swap.current").write_text(f"{2500 * MB}\n")
        ak, room = [[(self.parent, 8000)], [1000, 9000, 40.0]], (8, 0, [])     # ak's slice, still read
        lowered, alone = partial(self.set, high=2000, used=1900), [None] * 3     # a slice it is not in
        for units, group, at, values, change, want in (     # while its use is read: made again or changed
                (host.PLANNED_RUN, self.runs, "high", {}, remake, (ak[0], None, ak[1])),
                (host.PLANNED_RUN, self.runs, "high", {}, lowered, (ak[0], room, ak[1])),
                (host.PLANNED_HERE, local, "high", {}, lowered, ([], room, alone)),
                (host.PLANNED_RUN, self.runs, "high", {"max": 1000, "used": 900}, partial(
                    self.set, high=2000), ([*ak[0], (self.runs, 100)], room, ak[1])),     # its max holds
                (host.PLANNED_RUN, self.runs, "max", {"high": 1000, "max": 8000, "used": 900}, partial(
                    self.set, max=2000), ([(self.runs, 100), *ak[0]], room, ak[1])),     # and its high
                # made again at the same ceiling, more of it cache: none of the old use less the new cache
                (host.PLANNED_HERE, local, "current", {}, partial(remake, high=8000, cached=7000),
                 ([], None, alone)),
                (host.PLANNED_HERE, self.parent, "current", {}, remake, ([], None, alone))):
            self.set(group, **{"high": 8000, "used": 7900, "tasks": 1, "tasks_max": 9, **values})
            self.join(None, self.seat if units is host.PLANNED_RUN else group)
            changed = []

            def between(path, **kw):
                found = number(path, **kw)
                if path.resolve() == group / f"memory.{at}" and not changed:
                    changed.append(change(group))
                return found
            with patch.object(host, "_read_number", between):
                found = self.readings(units)     # its use unread; a slice it is not in, not read
            if group == self.runs and change is remake:
                self.assertIsNone(found["runs_memory_swap_mb"])
            rows = [(Path(g), free) for g, free, *_ in found["memory_groups"]]
            self.assertEqual((rows, found.get("task_room"),
                              [found[f"slice_memory_{k}"] for k in ("used_mb", "high_mb", "pressure")]), want)

if __name__ == "__main__":
    unittest.main(verbosity=2)
