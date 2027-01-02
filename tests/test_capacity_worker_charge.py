"""Worker startup peaks by role and growth from each local launch's own baseline."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext, suppress
import errno
import json
import os
from pathlib import Path
import resource
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.clock import Clock  # noqa: E402
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import (  # noqa: E402
    config, gate, gitcall, history, host, launch_marker, launch_memory, launch_samples, machine_turn,
    memory_forecast, orch, record, turns, worker)

RUN, PID, NOW = "fix-api", 4242, 10000     # NOW: the sandbox's fixed clock
MIB = 1 << 20


class WorkerCharge(Sandbox):
    def setUp(self):
        super().setUp()
        self.slice = self.root / "cgroup/runs.slice"
        self.boot, self.ticks = "boot-a", 7
        self.getpid = self.enterContext(patch.object(os, "getpid", return_value=PID + 1))
        for ctx in (patch.object(host, "PROC", self.root / "proc"),
                    patch.object(host, "CGROUP_ROOT", self.root / "cgroup"),
                    patch.object(orch, "run_slice_cgroup", lambda: self.slice),
                    patch.object(host, "alive", return_value=True),
                    patch.object(host, "process_identity",
                                 lambda _pid: {"boot": self.boot, "ticks": self.ticks, "started_at": 1.0}),
                    patch.object(history, "_unit_mb", return_value=5)):    # the run's own peak
            self.enterContext(ctx)
        os.environ.pop("AK_CGROUP_ROOT", None)
        (self.root / "proc" / str(PID)).mkdir(parents=True)
        self.run_dir = config.RUNS / RUN
        self.run_dir.mkdir()
        self.stamp = self.run_dir / worker.LAUNCHED
        self.addCleanup(launch_memory.clear_launch)
        history.start_run(RUN)
        self.ready()

    def ready(self, step="executor", **changes):
        """Everything a reading needs: the receipt, the stamp, the membership and the unit."""
        self.state = {"run_id": RUN, "state": "running", "pid": PID, "slot_waiting": False,
                      "process_identity": {"boot": self.boot, "ticks": self.ticks},
                      "slot_started_at": NOW - 100, "step": step, "step_at": NOW - 50,
                      "scope": f"agentkit-run-{RUN}", **changes}
        receipt = self.run_dir / "run.json"
        receipt.unlink(missing_ok=True)
        receipt.write_text(json.dumps(self.state))
        self.launch(10)
        self.unit(f"agentkit-run-{RUN}.scope")

    def replace_scope(self, step="executor", **changes):
        self.scope.rename(self.scope.with_name(f"gone-{self.scope.stat().st_ino}"))
        self.ready(step, **changes)

    def launch(self, age):
        self.stamp.unlink(missing_ok=True)
        self.stamp.touch()
        os.utime(self.stamp, (NOW - age, NOW - age))

    def unit(self, name, parent=None):
        self.scope = (parent or self.slice) / name
        self.scope.mkdir(parents=True, exist_ok=True)
        (self.root / "proc" / str(PID) / "cgroup").write_text(
            f"0::/{self.scope.relative_to(self.root / 'cgroup')}\n")
        self.holds(100)

    def holds(self, mb, *, cache=30, swap=20):
        (self.scope / "memory.current").write_text(str((mb + cache - swap) * MIB))
        (self.scope / "memory.stat").write_text(f"inactive_file {cache * MIB}\nactive_file 0\n")
        (self.scope / "memory.swap.current").write_text(str(swap * MIB))

    def row(self):
        with closing(sqlite3.connect(history.path())) as db:
            return db.execute("SELECT executor_start_mb, reviewer_start_mb, start_boot FROM runs "
                              "WHERE run_id=?", (RUN,)).fetchone()

    def sample(self):
        """The new columns after one sample, whose peak and return never depend on them."""
        self.assertEqual(history.sample_rss(RUN, PID), 5)
        self.assertEqual(history.get(RUN)["peak_rss_mb"], 5)
        return self.row()

    def refused(self, why):
        with self.subTest(why):
            self.holds(900)
            self.assertEqual(self.sample(), (None, None, None))
        self.ready()

    def test_unreadable_stamp_keeps_the_existing_peak(self):
        self.stamp.chmod(0o200)
        self.assertEqual(self.sample(), (100, None, "boot-a"))

    def test_local_launch_baseline_follows_the_current_worker(self):
        class Started(Exception):
            pass

        def call(role="executor", *, remote=False):
            def machine(*args, **_kw):
                if remote:
                    args[-1](["ssh"], machine="away")

            with patch.object(machine_turn, "call", machine), self.assertRaises(Started):
                worker.call(self.cfg, "opus", "fix it", self.root, self.root / "out", role)
            return launch_memory.snapshot()

        self.getpid.return_value = PID
        env = {worker.RUN_MARKER: str(self.run_dir)}
        for ctx in (patch.object(gitcall, "run_child_env", return_value=env),
                    patch.object(worker, "auth_ok", return_value=(True, "")),
                    patch.object(worker.box, "command", return_value=nullcontext(([], {}, {}))),
                    patch.object(worker, "limited", side_effect=Started)):
            self.enterContext(ctx)
        connect = self.enterContext(patch.object(sqlite3, "connect", side_effect=AssertionError))

        self.stamp.unlink()
        initial = call("fixer")
        self.assertTrue(initial.first)
        self.assertEqual(initial.mb, 100)
        self.assertEqual(initial.identity, launch_memory.Identity(
            self.run_dir, PID, self.boot, 7, "executor", NOW - 100, NOW - 50, self.scope, self.scope.stat().st_ino))
        stamp = self.stamp.stat()
        self.assertEqual(initial.stamp, (stamp.st_ino, stamp.st_mtime_ns))
        self.assertEqual(self.stamp.read_bytes(), b"")
        with ThreadPoolExecutor(1) as pool:
            self.assertIs(pool.submit(launch_memory.snapshot).result(), initial)
        with patch.object(os, "getpid", return_value=PID + 1):
            self.assertIsNone(launch_memory.snapshot())

        self.stamp.unlink()
        self.holds(180)
        held = host.held_mb

        def before(unit, *, swap):
            self.assertIsNone(launch_memory.snapshot())
            self.assertFalse(self.stamp.exists())
            return held(unit, swap=swap)

        with patch.object(host, "held_mb", before):
            retry = call()
        self.assertEqual((retry.first, retry.mb), (False, 180))
        stale = {**self.state, "slot_started_at": NOW - 300}
        for remote in (False, True):
            with patch.object(launch_memory, "_receipt", side_effect=[stale, self.state, self.state]):
                self.assertIsNone(call(remote=remote))
            self.stamp.unlink()
            self.assertFalse(call().first)
        self.assertIsNone(call("reviewer"))
        self.ready("reviewer", slot_started_at=NOW - 60)
        self.launch(70)    # a previous slot, same process and scope
        review = call("reviewer-pr")
        self.assertFalse(review.first)
        self.assertEqual(review.identity.step, "reviewer")
        self.assertEqual(review.identity.slot_started_at, NOW - 60)
        self.assertIsNone(call("reviewer", remote=True))
        self.ready("reviewer", slot_started_at=NOW - 55)
        self.launch(70)
        self.assertFalse(call("reviewer-pr").first)

        self.replace_scope("reviewer", slot_started_at=NOW - 50)
        self.launch(70)
        self.assertTrue(call("reviewer-pr").first)     # a fresh scope starts over

        self.ticks = 8
        self.ready("reviewer", slot_started_at=NOW - 48)
        self.launch(70)
        self.assertTrue(call("reviewer-pr").first)     # a new process birth starts over

        self.boot = "boot-b"
        self.ready("reviewer", slot_started_at=NOW - 47)
        self.launch(70)
        self.assertTrue(call("reviewer-pr").first)     # a new boot starts over

        def lose_stamp(unit, *, swap):
            mb = held(unit, swap=swap)
            self.stamp.unlink()
            return mb

        self.replace_scope(slot_started_at=NOW - 45)
        with patch.object(host, "held_mb", lose_stamp):
            retry = call()
        self.assertEqual((retry.first, retry.mb), (False, 100))

        self.replace_scope(slot_started_at=NOW - 40)
        self.assertFalse(call().first)    # already stamped in this slot
        with patch.object(host, "held_mb", side_effect=RuntimeError):
            self.assertIsNone(call())
        self.replace_scope(slot_started_at=NOW - 30)
        self.stamp.unlink()
        with patch.object(host, "held_mb", return_value=None):
            self.assertIsNone(call())
        self.stamp.unlink()
        self.assertFalse(call().first)

        def new_step(_unit, *, swap):
            self.ready("reviewer", slot_started_at=NOW - 30)
            return 900

        with patch.object(host, "held_mb", new_step):
            self.assertIsNone(call())
        self.assertFalse(call("reviewer").first)
        self.stamp.unlink()
        self.stamp.symlink_to(self.run_dir / "missing" / "stamp")
        with self.assertRaises(OSError):
            call("reviewer")
        self.assertIsNone(launch_memory.snapshot())
        connect.assert_not_called()

    def test_launch_marker_exists_only_for_the_current_local_attempt(self):
        prefix = f"/memfd:{launch_marker.PREFIX}:"
        real_pid, repo = int(os.readlink("/proc/self")), str(Path(__file__).resolve().parents[1])

        def markers(pid="self"):
            found = []
            for entry in os.scandir(f"/proc/{pid}/fd"):
                with suppress(OSError):
                    if (target := os.readlink(entry.path)).startswith(prefix):
                        found.append((int(entry.name), target))
            return found

        def open_fds():
            return len(os.listdir("/proc/self/fd"))

        scan_src = ("def scan(p):\n"
                    " r=[]\n"
                    " for e in os.scandir(f'/proc/{p}/fd'):\n"
                    "  try:\n"
                    "   if (t:=os.readlink(e.path)).startswith(pfx): r.append(t)\n"
                    "  except OSError: pass\n"
                    " return r\n")

        def from_other_process():
            code = f"import json,os,sys\npfx=sys.argv[2]\n{scan_src}print(json.dumps([scan(sys.argv[1]),scan('self')]))"
            return json.loads(subprocess.check_output([sys.executable, "-c", code, str(real_pid), prefix], text=True))

        launch_memory.clear_launch()
        base_fds = open_fds()
        self.assertEqual(markers(), [])
        with patch.object(sqlite3, "connect", side_effect=AssertionError):
            self.stamp.unlink()
            self.start_worker(80, age=10)
            first = launch_memory.snapshot()
            expected = launch_marker.label(first)
            target = f"/memfd:{expected} (deleted)"
            found = markers()
            self.assertEqual([t for _, t in found], [target])
            self.assertFalse(os.get_inheritable(found[0][0]))
            self.assertTrue(expected.startswith(f"{launch_marker.PREFIX}:{first.observed_ns}:1:"))
            for hidden in (str(self.run_dir), str(self.scope), RUN, self.boot):
                self.assertNotIn(hidden, expected)
            self.assertEqual({p.name for p in self.run_dir.iterdir()}, {"run.json", worker.LAUNCHED})
            self.assertEqual(from_other_process(), [[target], []])

            owner, stamp = first.identity, first.stamp
            base_digest = launch_marker.digest(owner, stamp)
            self.assertEqual(launch_marker.digest(
                owner._replace(slot_started_at=float(owner.slot_started_at), step_at=float(owner.step_at)),
                stamp), base_digest)
            for alt_owner, alt_stamp in (
                    (owner._replace(run_dir=config.RUNS / "other"), stamp),
                    (owner._replace(pid=owner.pid + 1), stamp), (owner._replace(ticks=owner.ticks + 1), stamp),
                    (owner._replace(boot="boot-z"), stamp), (owner._replace(step="reviewer"), stamp),
                    (owner._replace(slot_started_at=owner.slot_started_at + 1), stamp),
                    (owner._replace(step_at=owner.step_at + 1), stamp),
                    (owner._replace(unit=owner.unit.with_name("other.scope")), stamp),
                    (owner._replace(unit_inode=owner.unit_inode + 1), stamp),
                    (owner, (stamp[0] + 1, stamp[1])), (owner, (stamp[0], stamp[1] + 1))):
                self.assertNotEqual(launch_marker.digest(alt_owner, alt_stamp), base_digest)

            held, seen_mid = host.held_mb, []
            with patch.object(host, "held_mb", lambda u, *, swap: (seen_mid.append(markers()), held(u, swap=swap))[1]):
                self.start_worker(120, age=10)
            second = launch_memory.snapshot()
            self.assertEqual((seen_mid, second.stamp, second.first, first.first), ([[]], first.stamp, False, True))
            self.assertEqual([t for _, t in markers()], [f"/memfd:{launch_marker.label(second)} (deleted)"])
            self.assertNotEqual(launch_marker.label(second), expected)
            self.assertEqual(open_fds(), base_fds + 1)

            self.stamp.write_bytes(b"keep-stamp\n")
            stamp_ino = self.stamp.lstat().st_ino
            self.start_worker(130, age=8)
            nonempty = launch_memory.snapshot()
            self.assertEqual([t for _, t in markers()], [f"/memfd:{launch_marker.label(nonempty)} (deleted)"])
            self.assertEqual((self.stamp.read_bytes(), self.stamp.lstat().st_ino), (b"keep-stamp\n", stamp_ino))
            self.assertEqual({p.name for p in self.run_dir.iterdir()}, {"run.json", worker.LAUNCHED})
            if hasattr(os, "listxattr"):
                with suppress(OSError):
                    self.assertEqual(os.listxattr(self.stamp), [])
            self.stamp.chmod(0o200)
            try:
                self.start_worker(135, age=7)
                self.assertEqual((len(markers()), self.stamp.lstat().st_ino, self.stamp.lstat().st_mode & 0o777),
                                 (1, stamp_ino, 0o200))
            finally:
                self.stamp.chmod(0o600)

            linked_target = self.run_dir / "keep.txt"
            linked_target.write_bytes(b"target\n")
            self.stamp.unlink()
            self.stamp.symlink_to(linked_target)
            self.start_worker(140, age=6)
            self.assertEqual((markers(), self.stamp.is_symlink(), linked_target.read_bytes()), ([], True, b"target\n"))
            self.stamp.unlink()
            linked_target.unlink()

            self.start_worker(145, age=6)
            self.start_worker(145, age=6, role=None)    # remote retry retires the old marker
            self.assertEqual((markers(), launch_memory.snapshot()), ([], None))
            self.start_worker(150, age=5)
            with patch.object(host, "held_mb", side_effect=RuntimeError):
                self.start_worker(150, age=5)           # failed retry retires the old marker
            self.assertEqual(markers(), [])
            self.start_worker(155, age=4)
            self.stamp.unlink()
            self.stamp.symlink_to(self.run_dir / "missing" / "stamp")
            with self.assertRaises(OSError):
                self.start_worker(155, age=4)           # failed touch retires the old marker
            self.assertEqual(markers(), [])
            self.stamp.unlink()
            self.start_worker(160, age=4)
            self.assertEqual(len(markers()), 1)
            launch_memory.clear_launch()
            self.assertEqual((markers(), from_other_process(), open_fds()), ([], [[], []], base_fds))

        fork_code = (
            "import json,os,sys\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\n"
            f"from agentkit import launch_marker,launch_memory\npfx=sys.argv[2]\n{scan_src}"
            "o=launch_memory.Identity(Path('/r/fix-api'),os.getpid(),'b',7,'executor',1.0,2.0,Path('/u/a.scope'),9)\n"
            "obs=launch_memory.Observation(o,(3,4),100.0,True,None,55)\n"
            "n=launch_marker.publish(obs)\nr,w=os.pipe()\npid=os.fork()\n"
            "if pid==0:\n os.close(r);out=[scan('self'),launch_marker.publish(obs),scan('self')];"
            "os.write(w,json.dumps(out).encode());os.close(w);os._exit(0)\n"
            "os.close(w);c=json.loads(os.read(r,4096).decode());os.close(r);os.waitpid(pid,0)\n"
            "print(json.dumps([n,scan('self'),c]))"
        )
        fork_out = json.loads(subprocess.check_output([sys.executable, "-c", fork_code, repo, prefix], text=True))
        self.assertEqual((fork_out[1], fork_out[2]), ([f"/memfd:{fork_out[0]} (deleted)"], [[], None, []]))

        self.start_worker(90, age=3)
        self.assertEqual(len(markers()), 1)
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        held = []
        try:
            with open(os.devnull, "wb") as err:
                resource.setrlimit(resource.RLIMIT_NOFILE, (min(max(open_fds() + 8, 64), soft), hard))
                with suppress(OSError):
                    while True:
                        held.append(os.open(os.devnull, os.O_RDONLY))
                for _ in range(2):
                    os.close(held.pop())
                self.start_worker(95, age=3)
                self.assertIsNotNone(launch_memory.snapshot())
                self.assertEqual(markers(), [])
                self.assertEqual(worker.limited(["/bin/true"], None, stderr=err)[0], 0)
        finally:
            for fd in held:
                os.close(fd)
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
        self.holds(240)
        self.assertEqual(self.sample(), (240, None, self.boot))

        self.start_worker(90, age=3)
        for ctx, age, peak in (
                (patch.object(os, "memfd_create", side_effect=OSError(errno.ENOSYS, "no memfd")), 2, 260),
                (patch.object(launch_marker.sys, "platform", "darwin"), 1, 280),
                (patch.object(launch_marker, "publish", side_effect=RuntimeError), 0, 290)):
            with ctx:
                self.start_worker(100, age=age)
            self.assertEqual(markers(), [])
            self.holds(peak)
            self.assertEqual(self.sample(), (peak, None, self.boot))
        self.assertEqual(self.launches(), [
            (RUN, self.boot, NOW - 100, (NOW - 3) * 10**9, "executor", 0, 95, 240, 145),
            (RUN, self.boot, NOW - 100, (NOW - 2) * 10**9, "executor", 0, 100, 260, 160),
            (RUN, self.boot, NOW - 100, (NOW - 1) * 10**9, "executor", 0, 100, 280, 180),
            (RUN, self.boot, NOW - 100, NOW * 10**9, "executor", 0, 100, 290, 190)])
        launch_memory.clear_launch()
        self.assertEqual(markers(), [])

    def test_another_process_can_identify_a_launch_before_sampling(self):
        real_pid = int(os.readlink("/proc/self"))
        repo = str(Path(__file__).resolve().parents[1])
        fd_path = self.root / "proc" / str(PID) / "fd"
        fd_path.symlink_to(f"/proc/{real_pid}/fd")
        since, until = NOW - 100, NOW

        def lookup(state, stamp, cutoff, lo=since, hi=until):
            self.getpid.return_value = PID + 1
            self.assertIsNone(launch_memory.snapshot())
            with patch.object(launch_memory, "_current", None), \
                 patch.object(sqlite3, "connect", side_effect=AssertionError):
                return launch_memory.published(state, stamp, cutoff, lo, hi)

        self.stamp.unlink()
        self.start_worker(80, age=10, role="executor")
        self.state = {**self.state, "step": "reviewer", "step_at": NOW - 5}
        record.save_state(self.run_dir, self.state)
        self.start_worker(120, age=5, role="reviewer")
        switched = launch_memory.snapshot()
        self.assertFalse(switched.first)

        cutoff = time.monotonic_ns()
        st = self.stamp.lstat()
        stamp = (st.st_ino, st.st_mtime_ns)
        holder = dict(self.state)
        expected = (0, dict(run_id=RUN, boot=self.boot, launched_ns=st.st_mtime_ns,
                            observed_ns=switched.observed_ns))
        before_sample = lookup(holder, stamp, cutoff)
        self.assertEqual(before_sample, expected)
        self.assertIs(type(before_sample[0]), int)

        other_code = (
            "import json,os,sqlite3,sys\nfrom pathlib import Path\nfrom unittest.mock import patch\n"
            "sys.path.insert(0,sys.argv[1])\nfrom agentkit import config,host,launch_memory,orch\n"
            "root,holder,stamp,cutoff,lo,hi=json.loads(sys.argv[2])\nroot=Path(root)\n"
            "with patch.object(config,'RUNS',root/'runs'),patch.object(host,'PROC',root/'proc'),"
            "patch.object(host,'CGROUP_ROOT',root/'cgroup'),"
            "patch.object(orch,'run_slice_cgroup',lambda:root/'cgroup/runs.slice'),"
            "patch.object(host,'alive',return_value=True),"
            "patch.object(host,'process_identity',lambda _p:{'boot':holder['process_identity']['boot'],"
            "'ticks':holder['process_identity']['ticks'],'started_at':1.0}),"
            "patch.object(sqlite3,'connect',side_effect=AssertionError):\n"
            " print(json.dumps([launch_memory.snapshot(),launch_memory.published(holder,tuple(stamp),cutoff,lo,hi)]))"
        )
        other_arg = json.dumps([str(self.root), holder, list(stamp), cutoff, since, until])
        other_out = json.loads(subprocess.check_output(
            [sys.executable, "-c", other_code, repo, other_arg], text=True))
        self.assertEqual(other_out, [None, [0, expected[1]]])

        self.stamp.chmod(0o200)
        try:
            self.assertEqual(lookup(holder, stamp, cutoff), expected)
        finally:
            self.stamp.chmod(0o600)

        self.getpid.return_value = PID
        self.holds(160)
        self.assertEqual(self.sample(), (None, 160, self.boot))
        with closing(sqlite3.connect(history.path())) as db:
            self.assertEqual(before_sample, launch_memory.current(db, holder, st.st_mtime_ns, since, until))

        # An equal-time retry in the same slot keeps the digest identical; cutoff rejects it.
        self.start_worker(130, age=5, role="reviewer")
        retry = launch_memory.snapshot()
        self.assertEqual((retry.stamp, retry.identity), (stamp, switched.identity))
        self.assertGreater(retry.observed_ns, cutoff)
        self.assertIsNone(lookup(holder, stamp, cutoff))
        retry_cutoff = time.monotonic_ns()
        self.assertEqual(lookup(holder, stamp, retry_cutoff), (
            0, dict(run_id=RUN, boot=self.boot, launched_ns=st.st_mtime_ns, observed_ns=retry.observed_ns)))

        # Window, input, platform, and snapshot/live mismatches stay unknown.
        for args in ((holder, stamp, retry_cutoff, NOW - 4, until),
                     (holder, stamp, retry_cutoff, since, NOW - 6),
                     (None, stamp, retry_cutoff), (holder, (stamp[0],), retry_cutoff),
                     (holder, (True, stamp[1]), retry_cutoff), (holder, stamp, True),
                     (holder, stamp, -1), ({**holder, "step": "executor"}, stamp, retry_cutoff),
                     ({**holder, "slot_started_at": NOW - 99}, stamp, retry_cutoff)):
            self.assertIsNone(lookup(*args))
        for ctx in (patch.object(launch_marker.sys, "platform", "darwin"),
                    patch.object(host, "alive", return_value=False)):
            with ctx:
                self.assertIsNone(lookup(holder, stamp, retry_cutoff))

        # Recheck after reading the marker rejects mid-read stamp, process, or scope changes.
        real_read = launch_marker.read
        for mutate in (
                lambda: self.launch(4),
                lambda: setattr(self, "ticks", self.ticks + 1),
                lambda: (self.scope.rename(self.scope.with_name(f"gone-{self.scope.stat().st_ino}")),
                         self.unit(f"agentkit-run-{RUN}.scope"))):
            def during(owner, s, mutate=mutate):
                res = real_read(owner, s)
                mutate()
                return res
            with patch.object(launch_marker, "read", during):
                self.assertIsNone(lookup(holder, stamp, retry_cutoff))
            self.ticks = 7
            self.unit(f"agentkit-run-{RUN}.scope")
            self.start_worker(130, age=5, role="reviewer")
            st = self.stamp.lstat()
            stamp, retry_cutoff = (st.st_ino, st.st_mtime_ns), time.monotonic_ns()

        # Absent markers (remote retry or cleared launch) stay unknown.
        self.start_worker(130, age=5, role=None)
        self.assertIsNone(lookup(holder, stamp, time.monotonic_ns()))
        self.start_worker(130, age=5, role="reviewer")
        retry, st = launch_memory.snapshot(), self.stamp.lstat()
        stamp, retry_cutoff = (st.st_ino, st.st_mtime_ns), time.monotonic_ns()
        launch_memory.clear_launch()
        self.assertIsNone(lookup(holder, stamp, retry_cutoff))

        # Fake /proc/<pid>/fd: malformed, conflicting, unreadable, and never-open guarantees.
        fd_path.unlink()
        fd_path.mkdir()
        valid_target = f"/memfd:{launch_marker.label(retry)} (deleted)"
        fifo = self.root / "never-open.fifo"
        os.mkfifo(fifo)
        for name, target in (("3", fifo), ("4", "/memfd:other-lib (deleted)"), ("5", valid_target)):
            (fd_path / name).symlink_to(target)
        retry_expected = (0, dict(run_id=RUN, boot=self.boot, launched_ns=stamp[1],
                                  observed_ns=retry.observed_ns))
        real_open, real_readlink = os.open, os.readlink

        def guard_open(path, *args, **kw):
            self.assertFalse(str(path).startswith(str(fd_path) + os.sep))
            return real_open(path, *args, **kw)

        with patch.object(os, "open", guard_open):
            self.assertEqual(lookup(holder, stamp, retry_cutoff), retry_expected)

        (fd_path / "6").symlink_to("/dev/null")
        for err, want in ((FileNotFoundError(errno.ENOENT, "gone"), retry_expected),
                          (PermissionError(errno.EACCES, "denied"), None)):
            def readlink_err(p, err=err):
                if p.endswith("/6"):
                    raise err
                return real_readlink(p)
            with patch.object(os, "readlink", readlink_err):
                self.assertEqual(lookup(holder, stamp, retry_cutoff), want)
        (fd_path / "6").unlink()

        pfx, dig = f"/memfd:{launch_marker.PREFIX}", launch_marker.digest(retry.identity, stamp)
        for extra in (valid_target, f"{pfx}:{retry.observed_ns}:1:{dig} (deleted)", f"{pfx}:bad (deleted)"):
            (fd_path / "7").symlink_to(extra)
            self.assertIsNone(lookup(holder, stamp, retry_cutoff))
            (fd_path / "7").unlink()

        (fd_path / "5").unlink()
        for bad in (f"/memfd:{launch_marker.label(retry)}", f"{pfx}:01:0:{dig} (deleted)",
                    f"{pfx}:{retry.observed_ns}:2:{dig} (deleted)",
                    f"{pfx}:{retry.observed_ns}:0:{'0' * 32} (deleted)"):
            (fd_path / "5").symlink_to(bad)
            self.assertIsNone(lookup(holder, stamp, retry_cutoff))
            (fd_path / "5").unlink()

        (fd_path / "5").symlink_to(valid_target)
        (fd_path / "8").write_text("not-a-link")
        self.assertIsNone(lookup(holder, stamp, retry_cutoff))
        (fd_path / "8").unlink()
        fd_path.chmod(0o000)
        try:
            self.assertIsNone(lookup(holder, stamp, retry_cutoff))
        finally:
            fd_path.chmod(0o700)
        self.assertEqual(lookup(holder, stamp, retry_cutoff), retry_expected)

        self.stamp.unlink()
        self.stamp.symlink_to(self.run_dir / "run.json")
        self.assertIsNone(lookup(holder, stamp, retry_cutoff))

    def test_first_launch_keeps_its_startup_price_before_sampling(self):
        repo = "/work/acme"
        prices = history.PeakPrices()
        prices[repo] = 500
        prices.k, prices.since, prices.until = 1, NOW - 300, NOW
        prices.runs["prior"] = repo, NOW - 100
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(launch_memory.SCHEMA)
            db.execute("INSERT INTO launch_memory VALUES ('prior', ?, ?, ?, 0, 'executor', 1, 100, 900)",
                       (self.boot, NOW - 250, (NOW - 200) * 10**9))

        (host.PROC / str(PID) / "fd").symlink_to("/proc/self/fd")
        self.stamp.unlink()
        self.start_worker(80, age=6)
        first = launch_memory.snapshot()
        inode, launched = first.stamp
        projection = dict(run_id=RUN, boot=self.boot, launched_ns=launched,
                          observed_ns=first.observed_ns, startup_mb=900)

        def project(measured, cutoff=first.observed_ns):
            starter = gate.StartingHolder(dict(self.state, repo=repo), launched, measured,
                                          500 - (measured or 0), inode, cutoff)
            with patch.object(launch_memory, "_current", None):
                return memory_forecast.project(prices, {}, 500, [starter], at=NOW)

        details = dict(startup_mb=None, starters=[projection])
        self.assertEqual(project(80), (500, (820, 1), details))
        self.assertEqual(project(None), (500, (900, 1), details))
        fallback = 500, (420, 1), dict(startup_mb=None, starters=[None])
        self.assertEqual(project(80, first.observed_ns - 1), fallback)
        with patch.object(self, "ticks", self.ticks + 1):
            self.assertEqual(project(80), fallback)
        self.assertEqual([row[0] for row in self.launches()], ["prior"])

        self.holds(110)
        self.assertEqual(self.sample(), (110, None, self.boot))
        self.assertEqual(project(None), (500, (900, 1), details))
        self.assertEqual(project(80), (500, (820, 1), details))
        self.assertEqual(project(110), (500, (790, 1), details))

    def start_worker(self, mb, age=10, role="executor"):
        touch, at = Path.touch, time.time() - age

        def stamp(path):
            touch(path)
            os.utime(path, (at, at))

        self.getpid.return_value = PID
        self.holds(mb)
        with patch.object(Path, "touch", stamp):
            launch_memory.launch(self.run_dir, role)

    def launches(self):
        with closing(sqlite3.connect(history.path())) as db:
            return db.execute("SELECT run_id, boot, slot_started_at, launched_ns, role, first, "
                              "baseline_mb, peak_mb, growth_mb FROM launch_memory "
                              "ORDER BY launched_ns, observed_ns").fetchall()

    def test_each_launch_measures_growth_from_its_own_baseline(self):
        self.stamp.unlink()
        self.start_worker(80)
        with patch.object(host, "held_mb", wraps=host.held_mb) as held:
            for mb in (300, 200):
                self.holds(mb)
                self.assertEqual(self.sample(), (300, None, self.boot))
            self.assertEqual(held.call_count, 2)
        self.start_worker(120, age=5)
        self.holds(310)
        self.assertEqual(self.sample(), (310, None, self.boot))
        self.assertEqual(self.launches(), [
            (RUN, self.boot, NOW - 100, (NOW - 10) * 10**9, "executor", 1, 80, 300, 220),
            (RUN, self.boot, NOW - 100, (NOW - 5) * 10**9, "executor", 0, 120, 310, 190)])

    def test_launch_samples_retain_decreases(self):
        self.ready("reviewer")
        self.stamp.unlink()
        self.start_worker(80, role="reviewer")
        first = launch_memory.snapshot()
        write = history._write

        def delayed(*args, **kwargs):
            clock.return_value += 1000
            return write(*args, **kwargs)

        expected = []
        with patch.object(time, "monotonic_ns") as clock, patch.object(history, "_write", delayed):
            for i, mb in enumerate((443, 120, 121, 445), 1):
                clock.return_value = first.observed_ns + i
                expected.append((clock.return_value, mb))
                self.holds(mb)
                self.assertEqual(self.sample(), (None, max(443, mb), self.boot))

        self.start_worker(100, role="reviewer")
        retry = launch_memory.snapshot()
        self.assertEqual(first.stamp, retry.stamp)
        self.holds(160)
        with patch.object(time, "monotonic_ns", return_value=retry.observed_ns + 1):
            self.assertEqual(self.sample(), (None, 445, self.boot))

        db = self.enterContext(closing(sqlite3.connect(history.path())))
        db.execute("CREATE TRIGGER full BEFORE INSERT ON launch_samples "
                   "BEGIN SELECT RAISE(ROLLBACK, 'full'); END")
        self.holds(480)
        self.assertEqual(self.sample(), (None, 480, self.boot))
        history.finish_run(RUN, final_state="pass", started_at=NOW - 200)

        reader = self.enterContext(closing(history._connect(readonly=True)))
        reader.execute("BEGIN")
        _, keys = launch_memory.completed(reader, NOW - 100)
        original = RUN, self.boot, first.stamp[1], first.observed_ns
        later = RUN, self.boot, retry.stamp[1], retry.observed_ns
        self.assertEqual({key: row["peak_mb"] for key, row in keys.items()}, {original: 445, later: 480})
        db.execute("DROP TABLE launch_samples")
        self.assertEqual(launch_samples.completed(reader, keys),
                         {original: expected, later: [(retry.observed_ns + 1, 160)]})
        reader.rollback()
        self.assertEqual(launch_samples.completed(reader, keys), {})

    def test_worker_retry_keeps_growth_after_earning_its_slot_back(self):
        for ctx in (patch.dict(os.environ, AK_MAX_RUNS="1", AK_MIN_FREE_MB="0", AK_MAX_LOAD="0"),
                    patch.object(history, "recent_peak_rss_mb", return_value=100),
                    patch.object(gate, "time", Clock(self.fail)),
                    patch.object(host, "boot_id", lambda: self.boot),
                    patch.object(host, "proc_stat", lambda _pid: host.ProcStat("S", 1, self.ticks, 0))):
            self.enterContext(ctx)
        (self.run_dir / "log.txt").touch()
        self.stamp.unlink()
        slot1 = self.state["slot_started_at"]

        self.start_worker(80, age=10, role="executor")
        self.holds(200)
        self.assertEqual(self.sample(), (200, None, self.boot))

        record.save_state(self.run_dir, {**self.state, "step": "reviewer", "step_at": NOW - 5})
        self.start_worker(120, age=5, role="reviewer")
        self.holds(145)
        self.assertEqual(self.sample(), (200, 145, self.boot))

        places = []

        def backoff(delay):
            self.assertEqual(delay, 60)
            places.append(gate.slot_place(record.read_state(self.run_dir)))
            time.time.return_value += delay

        with patch.object(turns, "time", Clock(backoff)):
            turns.transient_wait(self.run_dir / "round-1" / "reviewer", 60)
        self.assertEqual(places, [None])
        after = record.read_state(self.run_dir)
        self.assertEqual(gate.slot_place(after), "holding")
        slot2 = after["slot_started_at"]
        self.assertEqual(slot2, NOW + 60)
        self.holds(900)
        self.assertEqual(self.sample(), (200, 145, self.boot))    # previous slot's observation stays rejected

        self.start_worker(135, age=0, role="reviewer")
        retry = launch_memory.snapshot()
        self.assertEqual((retry.first, retry.mb, retry.identity.slot_started_at), (False, 135, slot2))
        self.holds(155)
        self.assertEqual(self.sample(), (200, 155, self.boot))

        time.time.return_value += 10
        slot3 = time.time()
        self.replace_scope("executor", slot_started_at=slot3, step_at=slot3)
        os.utime(self.stamp, (slot2, slot2))
        self.start_worker(90, age=0, role="executor")
        self.holds(210)
        self.assertEqual(self.sample(), (210, 155, self.boot))

        self.assertEqual(self.launches(), [
            (RUN, self.boot, slot1, (NOW - 10) * 10**9, "executor", 1, 80, 200, 120),
            (RUN, self.boot, slot1, (NOW - 5) * 10**9, "reviewer", 0, 120, 145, 25),
            (RUN, self.boot, slot2, slot2 * 10**9, "reviewer", 0, 135, 155, 20),
            (RUN, self.boot, slot3, slot3 * 10**9, "executor", 1, 90, 210, 120)])
        with closing(sqlite3.connect(history.path())) as db:
            readings = list(launch_memory.readings(db, slot1, slot3 + 1, {RUN: ("acme", slot3 + 1)}))
            self.assertEqual(db.execute("SELECT observed_ns FROM retry_launches").fetchall(),
                             [(retry.observed_ns,)])
            with patch.object(history, "READINGS_KEPT_FOR", 5):
                self.sample()
            self.assertEqual(db.execute("SELECT * FROM retry_launches").fetchall(), [])
        self.assertEqual(readings, [("acme", 1, 200), ("acme", 0, 25), ("acme", 0, 20), ("acme", 1, 210)])

    def test_only_the_launch_still_current_across_the_read_gets_the_peak(self):
        self.start_worker(80)
        self.scope.rename(self.scope.with_name("gone"))
        self.unit(self.scope.name)
        self.holds(900)
        self.assertEqual(self.sample(), (900, None, self.boot))

        self.start_worker(120, age=5)
        self.holds(100)
        self.sample()
        measured = [(RUN, self.boot, NOW - 100, (NOW - 5) * 10**9, "executor", 0, 120, 100, 0)]
        self.assertEqual(self.launches(), measured)

        def retry(_unit, *, swap):
            self.start_worker(100, age=5, role=None)    # remote, even the same stamp
            return 950

        with patch.object(host, "held_mb", retry):
            self.assertEqual(self.sample(), (950, None, self.boot))
        self.holds(1000)
        self.assertEqual(self.sample(), (1000, None, self.boot))
        self.assertEqual(self.launches(), measured)

        self.start_worker(150, age=5)    # another local launch with the very same stamp
        self.sample()
        self.holds(180)
        self.sample()
        self.assertEqual(self.launches(), measured + [
            (RUN, self.boot, NOW - 100, (NOW - 5) * 10**9, "executor", 0, 150, 180, 30)])

    def test_missing_evidence_and_failed_recording_keep_the_ordinary_peaks(self):
        self.start_worker(60)
        self.launch(5)    # a valid stamp, but not the baseline's
        self.assertEqual(self.sample(), (60, None, self.boot))
        self.start_worker(80)
        with patch.object(host, "held_mb", return_value=None):
            self.assertEqual(self.sample(), (60, None, self.boot))
        with patch.object(launch_memory, "snapshot", side_effect=RuntimeError):
            self.assertEqual(self.sample(), (80, None, self.boot))
        with closing(sqlite3.connect(history.path())) as db:
            db.execute(launch_memory.SCHEMA)
            db.execute("CREATE TRIGGER full BEFORE INSERT ON launch_memory "
                       "BEGIN SELECT RAISE(ROLLBACK, 'full'); END")
        self.holds(300)
        self.assertEqual(self.sample(), (300, None, self.boot))
        self.assertEqual(self.launches(), [])

    def test_launch_history_expires_by_launch_time(self):
        self.start_worker(80)
        self.sample()
        self.ready("reviewer")
        self.start_worker(100, age=5, role="reviewer")
        self.holds(200)
        with patch.object(history, "READINGS_KEPT_FOR", 5):
            self.assertEqual(self.sample(), (80, 200, self.boot))
        self.assertEqual(self.launches(), [
            (RUN, self.boot, NOW - 100, (NOW - 5) * 10**9, "reviewer", 0, 100, 200, 100)])
        with closing(sqlite3.connect(history.path())) as db:
            self.assertEqual(db.execute("SELECT mb FROM launch_samples").fetchall(), [(200,)])

    def test_only_completed_launches_match_their_run_and_slot(self):
        start = 1_800_000_000
        since, finished, now = start + .375, start + 2.125, start + 3
        self.enterContext(patch.object(launch_memory.time, "time", return_value=now))
        stamp = start * 10**9 + 375_000_000
        end = start * 10**9 + 2_125_000_000
        db = self.enterContext(closing(sqlite3.connect(history.path())))
        db.execute("PRAGMA journal_mode=WAL")
        self.assertEqual(launch_memory.completed(db, since), ({}, {}))
        db.execute(launch_memory.SCHEMA)

        def launch(observed, run=RUN, *, boot=self.boot, slot=start, at=stamp, role="executor",
                   first=1, baseline=100, peak=150):
            db.execute("INSERT INTO launch_memory VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (run, boot, slot, at, observed, role, first, baseline, peak))

        db.execute("UPDATE runs SET started_at=?, finished_at=?, final_state='stopped'", (start, finished))
        launch(0)
        launch(1, role="reviewer", first=0, peak=90)
        for observed in range(3):
            launch(observed, boot="boot-b")
        launch(2, at=stamp - 1)
        launch(3, at=end + 1)
        launch(4, slot=since + 1, at=stamp + 10**9 - 1)
        launch(5, slot=start - 1)
        launch(6, boot=" \t")
        launch(7, first=2)
        launch(8, role="merge")
        launch(9, baseline="bad")
        launch(10, peak=float("inf"))
        launch(11, peak=0)
        launch(12)
        launch(13, at=end, slot=finished, first=0)
        launch(-1)
        launch(1.5)
        db.execute("UPDATE launch_memory SET boot=CAST(X'FF' AS TEXT) WHERE observed_ns=12")
        for run, started, ended, state in (
                ("pending", start, None, "running"), ("active", start, now, "running"),
                ("missing", start, None, "pass"), ("late", now, now, "pass"),
                ("future", start, now + 1, "pass"), ("bad", 0, now, "pass")):
            db.execute("INSERT INTO runs (run_id, started_at, finished_at, final_state) VALUES (?, ?, ?, ?)",
                       (run, started, ended, state))
            launch(0, run)
        db.commit()

        first = dict(run_id=RUN, boot=self.boot, launched_ns=stamp, observed_ns=0, role="executor",
                     first=1, slot_started_at=start, finished_at=finished, peak_mb=150, growth_mb=50)
        retry = dict(first, observed_ns=1, first=0, role="reviewer", peak_mb=90, growth_mb=0)
        slots = {(RUN, self.boot, start): first}
        keys = {(RUN, self.boot, stamp, 0): first, (RUN, self.boot, stamp, 1): retry}
        keys[RUN, self.boot, end, 13] = dict(first, launched_ns=end, observed_ns=13, first=0,
                                             slot_started_at=finished)
        for observed in range(3):
            keys[RUN, "boot-b", stamp, observed] = dict(first, boot="boot-b", observed_ns=observed)

        reader = self.enterContext(closing(sqlite3.connect(history.path())))
        reader.row_factory = sqlite3.Row
        reader.execute("PRAGMA query_only=ON")
        reader.execute("BEGIN")
        queries = []
        reader.set_trace_callback(queries.append)
        self.assertEqual(launch_memory.completed(reader, since), (slots, keys))
        self.assertEqual(len(queries), 1)
        with db:
            db.execute("UPDATE launch_memory SET peak_mb=300 WHERE run_id='pending'")
            db.execute("UPDATE runs SET finished_at=?, final_state='pass' WHERE run_id='pending'", (now,))
        self.assertEqual(launch_memory.completed(reader, since), (slots, keys))
        reader.rollback()
        final = dict(first, run_id="pending", finished_at=now, peak_mb=300, growth_mb=200)
        slots["pending", self.boot, start] = keys["pending", self.boot, stamp, 0] = final
        self.assertEqual(launch_memory.completed(reader, since), (slots, keys))
        self.assertEqual(launch_memory.completed(reader, 1e30), ({}, {}))

    def test_each_step_keeps_its_own_maximum_until_another_boot(self):
        self.assertEqual(self.sample(), (100, None, "boot-a"))
        self.holds(250)
        self.assertEqual(self.sample(), (250, None, "boot-a"))
        self.holds(80)
        self.assertEqual(self.sample(), (250, None, "boot-a"))
        self.ready("reviewer")
        self.assertEqual(self.sample(), (250, 100, "boot-a"))

        self.boot = "boot-b"
        self.assertEqual(self.sample(), (250, 100, "boot-a"))     # the receipt is the old boot's
        self.ready("reviewer")
        self.holds(60)
        self.assertEqual(self.sample(), (None, 60, "boot-b"))
        self.ready()
        self.assertEqual(self.sample(), (100, 60, "boot-b"))

    def test_the_measures_stay_out_of_a_runs_status(self):
        self.sample()
        self.assertFalse({"executor_start_mb", "reviewer_start_mb", "start_boot"} & set(history.get(RUN)))

    def test_an_older_history_gains_unknown_values(self):
        with closing(sqlite3.connect(history.path())) as db:
            for column in ("executor_start_mb", "reviewer_start_mb", "start_boot"):
                db.execute(f"ALTER TABLE runs DROP COLUMN {column}")
        self.stamp.unlink()
        self.assertEqual(self.sample(), (None, None, None))
        self.start_worker(80)
        self.holds(200)
        self.assertEqual(self.sample(), (200, None, self.boot))
        self.assertEqual(self.launches(), [
            (RUN, self.boot, NOW - 100, (NOW - 10) * 10**9, "executor", 1, 80, 200, 120)])

    def test_only_a_launch_of_this_slot_and_step_still_starting_counts(self):
        for age, slot in ((gate.STARTING, 1000), (-1, 1000), (101, 100)):
            self.ready(slot_started_at=NOW - slot, step_at=NOW - 1000)
            self.launch(age)
            self.refused(f"launched {age} s ago, in {slot} s ago")
        self.launch(51)
        self.refused("the step before launched it")
        self.stamp.unlink()
        self.refused("no launch")
        self.stamp.unlink()
        self.stamp.symlink_to(self.run_dir / "run.json")
        os.utime(self.stamp, (NOW - 10, NOW - 10), follow_symlinks=False)
        self.refused("a link is no stamp")
        for age in (0, 50):
            self.launch(age)
            self.assertEqual(self.sample(), (100, None, "boot-a"))
        self.ready(slot_started_at=NOW - 1000, step_at=NOW - 1000)
        self.launch(gate.STARTING - 1)
        self.holds(200)
        self.assertEqual(self.sample(), (200, None, "boot-a"))

    def test_only_this_runs_own_live_receipt_counts(self):
        for changes in ({"run_id": "other"}, {"state": "queued"}, {"run_depth": 1}, {"pid": PID + 1},
                        {"slot_started_at": None}, {"slot_started_at": "soon"}, {"step_at": None},
                        {"step": "done-when"}, {"step": None}, {"process_identity": None},
                        {"process_identity": {"boot": "boot-a"}}, {"process_identity": {"ticks": 7}},
                        {"process_identity": {"boot": "boot-a", "ticks": 8}},
                        {"process_identity": {"boot": "boot-z", "ticks": 7}}):
            self.ready(**changes)
            self.refused(str(changes))
        receipt = self.run_dir / "run.json"
        for text in ("", "[]", "{torn"):
            receipt.write_text(text)
            self.refused(f"receipt {text!r}")
        receipt.rename(self.run_dir / "moved.json")
        self.refused("no receipt")
        receipt.rename(self.run_dir / "moved.json")
        receipt.symlink_to(self.run_dir / "moved.json")
        self.refused("a linked receipt")
        receipt.unlink()
        os.mkfifo(receipt)
        self.refused("a pipe for a receipt")
        with patch.object(host, "process_identity", return_value=None):
            self.refused("no live identity")

    def test_only_the_runs_dedicated_unit_counts(self):
        name = f"agentkit-run-{RUN}"
        self.unit(f"{name}.scope", self.root / "cgroup/seats.slice")
        self.refused("outside the runs slice")
        self.unit(f"{name}-2.scope")
        self.refused("not the unit the receipt names")
        for scope in ("agentkit-job-acme", "agentkit-run-other"):
            self.ready(scope=scope)
            self.unit(f"{scope}.scope")
            self.refused(f"{scope} is no unit of this run")
        for scope in (None, "none"):
            self.ready(scope=scope)
            self.refused(f"scope {scope}")
        (self.root / "proc" / str(PID) / "cgroup").unlink()
        self.refused("no membership")
        self.ready(scope=f"{name}-2")
        self.unit(f"{name}-2.service")
        self.assertEqual(self.sample(), (100, None, "boot-a"))

    def test_only_a_positive_finite_reading_counts(self):
        for reading in (None, 0, float("nan"), float("inf")):
            with patch.object(host, "held_mb", return_value=reading):
                self.refused(f"reading {reading}")
        with patch.object(host, "held_mb", side_effect=RuntimeError):
            self.refused("a failed reading")

    def test_what_changes_during_the_reading_is_not_counted(self):
        def replaced():
            self.scope.rename(self.scope.with_name("gone"))
            self.unit(self.scope.name)

        for why, change in (
                ("launched again", lambda: self.launch(5)),
                ("unit replaced", replaced),
                ("moved", lambda: self.unit("elsewhere.scope")),
                ("next step", lambda: self.ready("reviewer")),
                ("run ended", lambda: self.ready(state="pass"))):
            def held(_unit, *, swap, change=change):
                change()
                return 900
            with patch.object(host, "held_mb", held):
                self.refused(why)


if __name__ == "__main__":
    unittest.main(verbosity=2)
