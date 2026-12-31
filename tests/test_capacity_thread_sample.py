"""The thread budget a run shares with its live peers (`task_room`), from fake cgroups and /proc."""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import host  # noqa: E402

OWN = "agentkit-run-w.scope"


class CapacityThreadSample(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="thread-sample-")))
        self.cg, self.proc = self.root / "cg", self.root / "proc"
        self.membership, self.parent = self.proc / "self/cgroup", self.cg / "agentkit.slice"
        self.runs, self.app = self.parent / "agentkit-runs.slice", self.cg / "app.slice/other.scope"
        self.enterContext(patch.object(host, "PROC", self.proc))
        self.enterContext(patch.dict(os.environ, AK_HOST_READINGS=""))
        self.tasks(self.runs / OWN, 2)
        self.join(None, self.runs / OWN)
        self.peers = []

    def tasks(self, group, current, ceiling=None):
        group.mkdir(parents=True, exist_ok=True)
        for name, value in (("pids.current", current), ("pids.max", ceiling)):
            if value is not None:
                (group / name).write_text(value if isinstance(value, str) else f"{value}\n")

    def join(self, pid, group, states="S"):
        """Place `pid` (this process for None) in `group`, its leader and any other threads in
        `states`; a None group ends it."""
        path = self.proc / str(pid or "self") / "cgroup"
        for n, state in enumerate(states):
            (at := path.parent / (f"task/{n}" if n else "")).mkdir(parents=True, exist_ok=True)
            (at / "stat").write_text(f"{pid} (run) {state}" + " 1" * 19)
        path.unlink() if group is None else path.write_text(f"0::/{group.relative_to(self.cg).as_posix()}\n")

    def peer(self, name, tasks=None, *, units=None, place=None):
        """A holder of a run in unit `name` of the runs slice, or at `place`: its pid."""
        self.peers.append((len(self.peers), pid := 1000 + len(self.peers), units or (name,)))
        if tasks is not None:
            self.tasks(self.runs / name, tasks)
        self.join(pid, place or self.runs / name)
        return pid

    def room(self, **modes):
        return host.host_readings(**{
            "cgroup_file": self.membership, "cgroup_root": self.cg, "slice_dir": self.parent,
            "cpu_dir": self.runs, "shared_memory": True, "memory_only": True, "units": (OWN,),
            "task_peers": self.peers, **modes}).get("task_room")

    def at(self, group, change, on=(1,), name="pids.current"):
        """Run `change(n)` just after the nth read of `group`'s `name`, or of pid `group`'s
        membership, for n in `on`."""
        pid = isinstance(group, int)
        real, seen = getattr(host, target := "process_cgroup" if pid else "_read_cgroup_file"), [0]

        def read(*args, **kw):
            hit = args == (group,) if pid else (
                args[1] == name and os.path.samestat(os.fstat(args[0]), group.stat()))
            text, seen[0] = real(*args, **kw), seen[0] + hit
            if hit and seen[0] in on:
                change(seen[0])
            return text
        return patch.object(host, target, read)

    def replace(self, group, how=shutil.copytree):
        """`group` made again by `how(old, group)`, as a slice restarted: where the old one went."""
        how(old := group.rename(group.with_name(f"{group.name}-{os.urandom(3).hex()}")), group)
        return old

    def test_the_tightest_bound_own_tasks_and_each_live_unit_once(self):
        s1, s3 = self.runs / "agentkit-run-s1.service", "agentkit-run-s3.scope"
        self.peer(s1.name, 48, place=s1 / "worker")
        self.join(self.peer(s1.name), s1, "ZS")     # its leader gone by pthread_exit, a thread left
        self.peer("agentkit-run-s2.scope", 10)
        self.peers.append((3, 4242, ("agentkit-run-s4.scope",)))     # its membership unread
        self.peer("other.scope", place=self.app)
        self.peer(s3, 5, units=("agentkit-run-s9.scope",))
        self.peer(OWN)
        self.tasks(self.runs, 67, 100)
        self.tasks(self.parent, 70, 99)
        rows = [(48, [0, 1]), (10, [2])]
        self.assertEqual(self.room(), (29, 2, rows))
        self.tasks(self.runs, 67, 67)
        with patch.object(host.time, "sleep", lambda _: None):
            self.assertEqual(self.room(memory_only=False), (0, 2, rows))
        for ceiling in ("max\n", "-1\n", "12.5\n", "٢٣\n", "9\n9\n", f"{2 ** 64}\n", "9" * 5000):
            self.tasks(self.runs, 67, ceiling)
            self.tasks(self.parent, 70, ceiling)
            self.assertIsNone(self.room(), ceiling[:30])
        self.tasks(self.parent, 70, 99)
        os.truncate(self.runs / "pids.max", 2 ** 40)     # sparse: read no further than a count needs
        self.assertEqual(self.room(), (29, 2, rows))
        own = self.runs / OWN
        for place, units in ((own, ("x.scope",)), (own / "sub", (OWN,)), (self.app, (OWN,)),
                             (self.runs / "bare.scope", ("bare.scope",))):     # no count there
            self.join(None, place)
            self.assertIsNone(self.room(units=units), place)
        self.join(None, own)
        self.assertIsNone(self.room(task_peers=[self.peers[i] for i in (3, 4, 5, 6)]))
        for current, want in ((70, (0, 2, [])), (71, (-1, 2, [])), (69, None)):
            self.tasks(self.parent, current, 70)
            self.assertEqual(self.room(task_peers=[]), want, current)
            self.assertEqual(self.room(task_peers=[self.peers[i] for i in (3, 4, 5, 6)]), want, current)
        self.tasks(self.parent, 70, 70)
        self.assertIsNone(self.room(units=(), task_peers=[]))
        with patch.object(host, "_read_cgroup_file", side_effect=AssertionError("read")):
            self.assertIsNone(self.room(task_peers=None))
        self.tasks(self.parent, 70, 99)
        with patch.dict(os.environ, AK_HOST_READINGS=json.dumps({"task_room": [1, 2, []]})), \
                patch.object(host, "process_cgroup", side_effect=AssertionError("read")), \
                patch.object(host, "_read_cgroup_file", side_effect=AssertionError("read")):
            self.assertEqual(self.room(), [1, 2, []])

    def test_counts_traded_at_equal_headroom_are_read_again(self):
        s1, s2, s3 = (self.runs / f"agentkit-run-s{n}.scope" for n in (1, 2, 3))
        for unit in (s1, s2, s3):
            self.peer(unit.name)

        def trade(_):
            self.tasks(s3, two := int((s2 / "pids.current").read_text()))
            self.tasks(s2, 95 - two)
        coherent = [(45, 2, [(48, [0]), (two, [1]), (95 - two, [2])]) for two in (47, 48)]
        for on in (*((n,) for n in range(1, 6)), range(1, 9)):    # once at each read, then at all
            for unit, tasks in ((s1, 48), (s2, 47), (s3, 48)):
                self.tasks(unit, tasks)
            self.tasks(self.runs, 145, 190)
            with self.at(s2, trade, on):
                self.assertIn(self.room(), coherent if len(on) == 1 else [None], on)

    def test_a_starter_shrinking_as_an_unrelated_unit_grows_is_read_again(self):
        s2, land = self.runs / "agentkit-run-s2.scope", self.runs / "agentkit-land-acme.scope"
        self.peer("agentkit-run-s1.scope", 48)
        self.peer(s2.name, 10)
        self.tasks(land, 20)
        self.tasks(self.runs, 80, 150)
        with self.at(s2, lambda _: (self.tasks(s2, 5), self.tasks(land, 25))):
            self.assertEqual(self.room(), (70, 2, [(48, [0]), (5, [1])]))
        for shares in (self.runs, self.parent):     # unrelated work alone moving the bound
            self.tasks(shares, 80, 150)
            with self.at(shares, lambda n: self.tasks(shares, 80 + n % 2), range(1, 7)):
                self.assertEqual(self.room(), (69, 2, [(48, [0]), (5, [1])]))

    def test_peers_gone_at_two_reads_leave_the_rest_and_what_they_freed(self):
        s1 = self.runs / "agentkit-run-s1.scope"
        first, twin, mine = self.peer(s1.name), self.peer(s1.name), self.peer(OWN)
        gone = [(self.peer(f"s{n}.scope"), self.runs / f"s{n}.scope") for n in (2, 3)]

        def leave(n):     # in the first and second passes: reaped, its unit gone, or a zombie
            pid, unit = gone[n // 2]     # still in its unit beside a task left there
            self.join(pid, None if freed else unit, "Z")
            if freed:
                shutil.rmtree(unit)
                self.tasks(self.runs, start + 3 - n // 2)
        both, one = (45, 2, [(48, [0, 1])]), (45, 2, [(48, [0])])
        for freed, start, also, want in (
                (0, 48, list, (43, 2, [(48, [0, 1])])), (1, 48, list, both),
                (1, 47, lambda: (self.tasks(s1, 48), self.tasks(self.runs, 50)), both),
                (1, 48, lambda: self.join(twin, None), one), (1, 48, lambda: self.join(mine, None), both),
                (1, 48, lambda: (self.join(first, None), self.join(twin, None)), None),
                (1, 48, lambda: (self.join(first, None), self.join(twin, None), self.tasks(self.runs, 50, 50)), (0, 2, [])),
                (1, 48, lambda: self.join(None, self.app), None)):
            for pid, unit in ((None, own := self.runs / OWN), (first, s1), (twin, s1), (mine, own), *gone):
                self.join(pid, unit)
                self.tasks(unit, {s1: start, own: 2}.get(unit, 1))
            self.tasks(self.runs, start + 4, 95)
            with self.at(self.runs, lambda n: (leave(n), n == 3 and also()), (1, 3)):
                self.assertEqual(self.room(), want, start)

    def test_placings_changed_while_counted_pass_again(self):
        s1, late, alternate = (self.runs / name for name in ("agentkit-run-s1.scope", "s2.scope", "w.service"))
        self.peer(s1.name, 48)
        twin, joining = self.peer(s1.name), self.peer(late.name, 11, place=self.runs / "elsewhere.scope")
        self.tasks(alternate, 7)
        self.tasks(self.runs, 70, 100)
        for pid, place, own, rows in ((twin, None, 2, [(48, [0])]), (joining, late, 2, [(48, [0]), (11, [2])]),
                                      (None, alternate, 7, [(48, [0]), (11, [2])])):
            with self.at(s1, lambda _: self.join(pid, place), (2,)):     # after the last counts
                self.assertEqual(self.room(units=(OWN, alternate.name)), (30, own, rows))

    def test_counts_and_headroom_come_from_one_live_chain(self):
        s1, s2 = (self.runs / f"agentkit-run-s{n}.scope" for n in (1, 2))
        self.peer(s1.name, 48)
        last = self.peer(s2.name, 10)
        self.tasks(self.runs, 70, 100)
        rows, renewed = [(48, [0]), (10, [1])], (30, 2, [(10, [0]), (10, [1])])
        link = lambda old, new: new.symlink_to(old)
        move = lambda old, new: (new.mkdir(), [(old / n).rename(new / n) for n in os.listdir(old)])
        with self.at(self.cg, lambda _: self.replace(self.parent, move), (2,)):     # between walks
            self.assertEqual(self.room(), (30, 2, rows))
        with self.at(self.runs, lambda _: self.replace(self.parent), (1, 3, 5)):     # in every pass
            self.assertIsNone(self.room())
        with self.at(self.runs, lambda _: shutil.rmtree(self.replace(self.parent)), name="pids.max"):
            self.assertEqual(self.room(), (30, 2, rows))     # mid-read
        renew = lambda _: (self.replace(group, how), self.tasks(s1, 10))     # a unit or its path
        for how in (shutil.copytree, move, link):
            for group in (self.parent, self.runs, s1, self.runs / OWN):
                self.tasks(s1, 48)
                with self.at(last, renew, (3,)):     # at the last membership read
                    self.assertEqual(self.room(), renewed if how is not link
                                     else (30, 2, [(10, [1])]) if group == s1 else None, group)
                if how is link:     # a directory again
                    self.replace(group)
        with self.at(s2, lambda _: self.replace(s2), (1, 3, 5)):
            self.assertIsNone(self.room())
        with self.at(s2, lambda _: (self.join(last, self.app), self.tasks(self.runs, 50))):
            self.assertEqual(self.room(), (50, 2, [(10, [0])]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
