"""A new run waits for the thread slots it takes beside its live siblings: the fewest any pids.max
of the runs slice or an ancestor leaves, read by `host._task_room` from fake cgroups and /proc."""

from contextlib import closing
from itertools import count
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

sys.path.extend([str(REPO := Path(__file__).resolve().parents[1]), str(REPO / "tests")])
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, gate, history, host, orch, record, stuck, worker  # noqa: E402

NOW, READ = 10 * 86400, host.host_readings
OWNER = {"pid": 999999, "process_identity": {"boot": "test", "ticks": 1}}
VM = {"cpus": 4, "mem_total_mb": 16000, "free_mb": 12000}


class CapacityThreadRoom(Sandbox):
    def setUp(self):
        super().setUp()
        self.cg, self.proc, self.membership, self.pids = (
            self.root / "cg", self.root / "proc", self.root / "cgroup", count(10001))
        service = self.cg / f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"
        self.app, self.parent = service / "app.slice/other.scope", service / "agentkit.slice"
        self.runs = self.parent / "agentkit-runs.slice"
        self.own = self.runs / "agentkit-run-w.scope"
        for name in ("AK_HOST_READINGS", "AK_MIN_FREE_MB", "AK_MAX_LOAD", "AK_MAX_RUNS"):
            os.environ.pop(name, None)
        os.environ.update({"AK_CGROUP_ROOT": str(self.cg), "AK_CGROUP_FILE": str(self.membership),
                           orch.SOCKET_ENV: orch.SOCKET})
        for target, name, value in (
                (host, "host_readings", READ), (host, "PROC", self.proc),
                (host, "cpu_count", lambda: 4), (gate.time, "sleep", lambda _: None),
                (gate.time, "time", lambda: NOW), (gate, "STARTING", 180), (gate, "SLOT_POLL", 30),
                (history, "recent_peak_rss_mb", lambda *_: 500.0),
                (record, "process_owner", lambda: dict(OWNER)),
                (record, "process_active", lambda run: run.get("state") == "running")):
            self.stack.enter_context(patch.object(target, name, value))
        for path, text in ((self.proc / "meminfo", "MemTotal: 16384000 kB\nMemAvailable: 12000000 kB\n"),
                           (self.runs / "cpu.stat", "usage_usec 0\n")):    # CPU and RAM to spare
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.tasks((self.own, 2))
        self.join(self.own)

    def tasks(self, *rows):
        """Each (group, pids.current[, pids.max]): written, None removed, ... kept."""
        for group, *values in rows:
            group.mkdir(parents=True, exist_ok=True)
            for name, value in zip(("pids.current", "pids.max"), values):
                if value is None:
                    (group / name).unlink(missing_ok=True)
                elif value is not ...:
                    (group / name).write_text(value if isinstance(value, str) else f"{value}\n")

    def join(self, group, pid=None):
        """This process, or a sleeping task `pid` as host reads a peer, in `group`; None leaves."""
        at = self.membership if pid is None else self.proc / str(pid) / "cgroup"
        at.parent.mkdir(parents=True, exist_ok=True)
        if pid:
            (at.parent / "stat").write_text(f"{pid} (run) S" + " 1" * 19)
        if group is None:
            at.unlink(missing_ok=True)
        else:
            at.write_text(f"0::/{group.relative_to(self.cg).as_posix()}\n")

    def save(self, name, **state):
        (run := config.RUNS / name).mkdir(parents=True, exist_ok=True)
        record.save_state(run, {"run_id": name, **state})
        return run

    def sibling(self, name, tasks=None, *, unit=None, settled=True, below="", pid=None):
        """Run `name` holding a slot from its unit (`unit`, else its scope's), its process `pid`,
        a new one unless named, there or `below` it: that pid."""
        group, pid = self.runs / (unit or f"agentkit-run-{name}.scope"), pid or next(self.pids)
        if tasks is not None:
            self.tasks((group, tasks))
        self.join(group / below, pid)
        run = self.save(name, state="running", slot_waiting=False, run_depth=0, pid=pid,
                        scope=group.stem, slot_started_at=NOW - 300)
        if settled:
            (run / worker.LAUNCHED).touch()
            os.utime(run / worker.LAUNCHED, (NOW - 250, NOW - 250))
        return pid

    def queued(self, name="w", **extra):
        state = {"run_id": name, "state": "queued", "slot_waiting": True, "run_depth": 0,
                 "queued_at": NOW, "started_at": NOW, "round_summaries": [],
                 "scope": "agentkit-run-w", **OWNER, **extra}
        return self.save(name, **state), state

    def claim(self, readings=None, **extra):
        """Whether a queued run goes in, ended once it does, and its state."""
        if admitted := gate.claim_slot(state := self.queued(**extra)[1], readings):
            self.save("w", state="pass")
        return admitted, state

    def bound(self, group, current, ceiling):
        """With `group` at `ceiling` a run waits for threads, at one more it goes in: the wait."""
        self.tasks((group, current, ceiling))
        admitted, state = self.claim()
        self.assertEqual((admitted, state.get("slot_wait_kind")), (False, "count"), ceiling)
        self.tasks((group, current, ceiling + 1))
        self.assertTrue(self.claim()[0], (group, ceiling + 1))
        return state

    def at(self, group, change, on=1):
        """Run `change()` just after the `on`th read of `group`'s pids.current; the reads seen."""
        real, identity, seen = host._read_cgroup_file, group.stat(), []

        def read(fd, name, *args, **kw):
            text = real(fd, name, *args, **kw)
            if name == "pids.current" and os.path.samestat(os.fstat(fd), identity):
                seen.append(name)
                len(seen) == on and change()
            return text
        return patch.object(host, "_read_cgroup_file", read), seen

    def test_a_run_waits_for_what_a_settled_sibling_holds_under_the_tightest_ceiling(self):
        self.own = self.runs / "agentkit-run-w.service"
        self.join(self.own)
        self.tasks((self.own, 2), (self.runs / "agentkit-run-s1.scope", 99),
                   (self.runs / "agentkit-land-acme.scope", 200), (self.runs, 50, 96))
        self.sibling("s1", 48, unit="agentkit-run-s1.service", below="worker")
        with patch.object(history, "recent_peak_rss_mb", return_value=None), \
                patch.object(gate, "_shows_nothing_yet", side_effect=AssertionError("an age read")):
            self.assertTrue(self.claim()[0])
        self.assertEqual(self.bound(self.runs, 50, 95)["slot_wait_reason"],
                         "waiting for thread slots · 45 left, a run needs 46")
        for current, ceiling in ((50, "max"), (None, 95), (50, "bad")):
            self.tasks((self.runs, current, ceiling))
            self.bound(self.parent, 100, 145)
        mine, polls = {"pid": os.getpid(), "process_identity": {"boot": "test", "ticks": 1}}, []
        self.tasks((self.parent, 100, 145))
        history.start_run("waiter", repo="acme")
        (run := self.queued("waiter", **mine)[0]).joinpath("log.txt").write_text("")
        with patch.object(gate.time, "sleep", lambda s: s >= 1 and (  # SLOT_POLL's, no sample's
                polls.append(s), self.tasks((self.parent, 100, 146)))), \
                patch.object(record, "process_owner", return_value=mine):
            final = gate.wait_for_slot(run)
        with closing(history._connect(readonly=True)) as db:
            kinds = db.execute("SELECT wait_kind FROM phases WHERE run_id='waiter'").fetchall()
        self.assertEqual((len(polls), final["state"], final["pid"], kinds),
                         (1, "running", os.getpid(), [("count",)]))

    def test_starting_siblings_grow_to_the_lower_median_of_the_settled_once_per_unit(self):
        s1, s2, s3 = (self.runs / f"agentkit-run-s{n}.scope" for n in (1, 2, 3))
        self.sibling("s1", 48)
        twin = self.sibling("s2", 10, settled=False)
        self.sibling("s2-twin", unit=s2.name, settled=False, pid=twin)
        self.assertEqual(self.bound(self.runs, 60, 143)["slot_wait_reason"],    # each unit once
                         "waiting for thread slots · 83 left, 1 starting run may take 38 more, "
                         "a run needs 46")
        self.save("s2-twin", state="pass")
        for ceiling in (self.runs, self.parent):    # counts traded as they are read: one reading
            for group, tasks, current, then in ((ceiling, 2, 52, 48), (s2, 48, 98, 2)):
                self.tasks((self.runs, current, "max"), (self.parent, current, "max"),
                           (ceiling, current, 100), (s2, tasks))
                with self.at(group, lambda c=ceiling, t=then: self.tasks((s2, t), (c, 50 + t)))[0]:
                    self.assertFalse(self.claim()[0], (ceiling, group))
        self.tasks((self.parent, ..., "max"))
        self.sibling("s2", 10, pid=twin)
        self.bound(self.runs, 60, 67)
        pid = self.sibling("s3", 30, settled=False)
        self.tasks((s1, 2), (s2, 2), (self.runs, 50, 77))
        for place, admitted in ((s3, False), (self.app, True), (s3, False)):
            self.join(place, pid)
            self.assertEqual(self.claim()[0], admitted, place)

    def test_only_the_controller_in_its_unit_and_peers_in_theirs_count(self):
        s1, pid = self.runs / "agentkit-run-s1.scope", self.sibling("s1", 48)
        self.tasks((self.runs, 50, 95))
        for place, at, admitted in ((self.own, None, False), (self.app, None, True),
                                    (self.own, None, False), (self.runs / "s9.scope", pid, True)):
            self.join(place, at)
            self.assertEqual(self.claim()[0], admitted, place)
        self.join(s1, pid)
        self.tasks((s1, 2, "max"), (self.runs, 50, 50))    # exhausted, it holds even a small run
        self.assertFalse(self.claim()[0])
        self.tasks((s1, 48), (self.runs, 49, 50))    # freeing a thread admits once its forecast leaves
        self.assertFalse(self.claim()[0])
        self.save("s1", state="pass")
        self.assertTrue(self.claim()[0])

    def test_full_shared_limit_without_a_build_peer(self):
        service = self.parent.parent
        self.tasks((self.own, 1))
        for group, clear in ((self.runs, ()), (self.parent, (self.runs,)),
                             (service, (self.runs, self.parent))):
            for above in clear:
                self.tasks((above, 2, "max"))
            self.assertEqual(self.bound(group, 2, 2)["slot_wait_reason"],
                             "waiting for thread slots · 0 left")
            self.tasks((group, 3, 2))    # already exceeded is full too
            admitted, state = self.claim()
            self.assertEqual((admitted, state.get("slot_wait_kind"), state.get("slot_wait_reason")),
                             (False, "count", "waiting for thread slots · 0 left"), group)
            self.tasks((group, 1, 2))    # one free place is enough with no peer to forecast from
            self.assertTrue(self.claim()[0], group)
            self.tasks((group, 2, "max"))
        self.sibling("s1", 2)
        self.tasks((self.runs, 4, 4))
        self.save("s1", state="pass")    # last peer ending still holds while the slice stays full
        self.assertFalse(self.claim()[0])
        self.tasks((self.runs, 3, 4))
        self.assertTrue(self.claim()[0])
        mine, polls = {"pid": os.getpid(), "process_identity": {"boot": "test", "ticks": 1}}, []
        self.tasks((self.runs, 2, "max"), (self.parent, 2, 2))
        history.start_run("alone", repo="acme")
        (run := self.queued("alone", **mine)[0]).joinpath("log.txt").write_text("")
        with patch.object(gate.time, "sleep", lambda s: s >= 1 and (
                polls.append(s), self.tasks((self.parent, 1, 2)))), \
                patch.object(record, "process_owner", return_value=mine):
            final = gate.wait_for_slot(run)
        self.save("alone", state="pass")
        with closing(history._connect(readonly=True)) as db:
            kinds = db.execute("SELECT wait_kind FROM phases WHERE run_id='alone'").fetchall()
        self.assertEqual((len(polls), final["state"], final["pid"], kinds),
                         (1, "running", os.getpid(), [("count",)]))
        self.tasks((self.parent, 2, "max"))
        for rows in (*(((self.runs, 2, ceiling),) for ceiling in (None, "max\n", "-1\n", "bad\n")),
                     ((self.runs, None, 2),),
                     ((self.own, 1, 1), (self.runs, 2, "max"), (self.parent, 2, "max")),
                     ((self.own, 0, "max"), (self.runs, 2, 2)),
                     ((self.own, None, "max"), (self.runs, 2, 2))):
            self.tasks(*rows)
            self.assertTrue(self.claim()[0], rows)
        self.tasks((self.own, 1, "max"), (self.runs, 2, 2))
        for place in (self.app, self.own / "sub"):
            self.join(place)
            self.assertTrue(self.claim()[0], place)
        self.join(self.own)
        self.assertNotIn("task_room", {**host.host_readings(), **gate._run_readings()})
        green = {"waiting_on": {"line": "land-acme.lock", "joined": 1, "land": "tree"}}
        for env, extra, admitted in (({}, {"first": True}, False), ({}, {"scope": "none"}, True),
                                     ({}, {"run_depth": 1}, True), ({}, green, True),
                                     ({"AK_MAX_RUNS": "0"}, {}, True)):
            with patch.dict(os.environ, env):
                self.assertEqual(self.claim(**extra)[0], admitted, (env, extra))
        with patch.object(stuck, "slot_stall", return_value="w"):
            self.assertIn("thread slots", (stalled := self.claim())[1]["slot_stall"])
            self.assertTrue(stalled[0])
        for room, admitted in (((0, 1, []), False), ((-1, 1, []), False),
                               ((1, 1, []), True), ((0, 0, []), True)):
            with patch.object(host, "process_cgroup", side_effect=AssertionError):
                self.assertEqual(self.claim(readings={**VM, "task_room": room})[0], admitted, room)
        with self.at(self.own, lambda: (self.join(self.app), self.tasks((self.own, 2))))[0]:
            self.assertTrue(self.claim()[0])
        # A unit-memory wake probe does not request task_peers and must not walk pids files.
        self.join(self.own)
        self.tasks((self.own, 1, "max"), (self.runs, 2, 100))
        for name, value in (("max", 1024 << 20), ("current", 900 << 20), ("stat", "inactive_file 0"),
                            ("swap.current", 0)):
            (self.runs / f"memory.{name}").write_text(f"{value}\n")
        self.assertEqual((res := self.claim())[0], False)
        self.assertEqual(res[1]["slot_wait_kind"], "unit memory")
        with patch.object(host, "_read_cgroup_file", wraps=host._read_cgroup_file) as reads:
            self.assertEqual(gate._REFUSAL.probe(), "busy")
        self.assertFalse([c.args[1] for c in reads.call_args_list if c.args[1].startswith("pids.")])

    def test_unread_ceilings_bypasses_a_stall_and_injected_readings_admit(self):
        s1, _ = self.runs / "agentkit-run-s1.scope", self.sibling("s1", 48)
        for rows in (*(((self.runs, 50, ceiling),) for ceiling in (
                None, "max\n", "-1\n", "bad\n", "12.5\n", "٢٣\n", "9" * 65 + "\n")),
                ((s1, 48, 48), (self.own, 2, 3), (self.runs, 50, "max")),
                ((s1, 48, "max"), (self.own, None, "max"), (self.runs, 50, 95)),
                ((self.own, 0),), ((self.own, 2), (s1, None))):
            self.tasks(*rows)
            self.assertTrue(self.claim()[0], rows)
        self.tasks((s1, 48), (self.runs, 50, 95))
        green = {"waiting_on": {"line": "land-acme.lock", "joined": 1, "land": "tree"}}
        for env, extra, admitted in (({}, {"first": True}, False), ({}, {"scope": "none"}, True),
                                     ({}, {"run_depth": 1}, True), ({}, green, True),
                                     ({"AK_MAX_RUNS": "0"}, {}, True)):
            with patch.dict(os.environ, env):
                self.assertEqual(self.claim(**extra)[0], admitted, (env, extra))
        with patch.object(stuck, "slot_stall", return_value="w"):
            self.assertIn("thread slots", (stalled := self.claim())[1]["slot_stall"])
            self.assertTrue(stalled[0])
        injected = {"AK_HOST_READINGS": json.dumps({**VM, "task_room": ["bad", 0, None]})}
        for env, readings in ((injected, None), ({}, VM)):
            with patch.dict(os.environ, env), \
                    patch.object(host, "process_cgroup", side_effect=AssertionError):
                self.assertTrue(self.claim(readings=readings)[0])
        self.assertNotIn("task_room", {**host.host_readings(), **gate._run_readings()})
        (outside := self.root / "outside").write_text("95\n")
        (ceiling := self.runs / "pids.max").unlink()
        for make in (lambda path: path.symlink_to(outside), os.mkfifo):
            make(ceiling)
            self.assertTrue(self.claim()[0], make)
            ceiling.unlink()
        self.tasks((self.runs, 50, 95))
        for group in (self.runs, self.parent, self.cg):    # only the configured root may be a link
            group.symlink_to(moved := group.rename(self.root / "moved"), target_is_directory=True)
            self.assertEqual(self.claim()[0], group != self.cg, group)
            group.unlink()
            moved.rename(group)

    def test_changes_while_read_are_read_again(self):
        s1, pid = self.runs / "agentkit-run-s1.scope", self.sibling("s1", 48)

        def anew(group, *counts):    # made again, as a restarted unit or slice is
            shutil.copytree(old := group.rename(group.with_name("old")), group)
            shutil.rmtree(old)
            self.tasks((group, *counts))
        left = lambda group, tasks: self.tasks((group, tasks), (self.runs, 49))
        for label, watch, ceiling, change, on in (
                ("peer moves", s1, 94, lambda: (self.join(self.app, pid), left(s1, 47)), 1),
                ("peer exits", self.runs, 94, lambda: (self.join(None, pid), left(s1, 47)), 2),
                ("peer anew", self.runs, 57, lambda: (anew(s1), left(s1, 10)), 2),
                ("controller anew", self.runs, 90, lambda: (anew(self.own), left(self.own, 10)), 2),
                ("runs anew", self.runs, 95, lambda: anew(self.runs, 50, "max"), 1),
                ("parent anew", self.parent, 95, lambda: anew(self.parent, 50, "max"), 1),
                ("controller moves", self.own, 94,
                 lambda: (self.join(self.app), left(self.own, 1)), 1)):
            limited = watch == self.parent
            self.tasks((self.own, 2), (s1, 48), (self.parent, 50, ceiling if limited else "max"),
                       (self.runs, 50, "max" if limited else ceiling))
            self.join(s1, pid)
            with (read := self.at(watch, change, on))[0]:
                self.assertTrue(self.claim()[0], label)
            self.assertGreaterEqual(len(read[1]), on, label)


if __name__ == "__main__":
    unittest.main()
