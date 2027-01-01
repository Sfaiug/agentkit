"""A loop samples its whole process tree without reading the rest of the machine."""

from contextlib import contextmanager
import ctypes
import fcntl
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, history, host, retention, run_storage
from test_proc_stat import stat_line


class SamplerTree(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "HOME", home))
        history.start_run("run")
        self.proc = home / "proc"
        self.enterContext(patch.object(host, "PROC", self.proc))
        for pid, parent in ((10, 1), (20, 10), (30, 10), (40, 20), (50, 1)):
            process = self.proc / str(pid)
            (process / "task" / str(pid)).mkdir(parents=True)
            (process / "stat").write_text(stat_line(pid, "worker", "S", parent, 123))
        self.rss = {10: 1 << 20, 20: None, 30: 2 << 20, 40: 1 << 19, 50: 1 << 30}
        self.resident = self.enterContext(patch.object(host, "resident_bytes", side_effect=self.rss.get))
        self.stat = self.enterContext(patch.object(host, "proc_stat", wraps=host.proc_stat))

    def children(self):
        for task, children in (("10/task/10", "30 "), ("10/task/11", "20 30 "),
                               ("20/task/20", ""), ("20/task/21", "40 "),
                               ("30/task/30", ""), ("40/task/40", ""), ("50/task/50", "")):
            directory = self.proc / task
            directory.mkdir(exist_ok=True)
            (directory / "children").write_text(children)

    def sample(self, expected=3.5):
        self.stat.reset_mock()
        self.resident.reset_mock()
        self.assertEqual(history.sample_rss("run", 10), expected)
        self.assertCountEqual([call.args[0] for call in self.resident.call_args_list], [10, 20, 30, 40])
        return [int(call.args[0]) for call in self.stat.call_args_list]

    def test_each_process_once_and_only_the_largest_sample_stays(self):
        self.children()
        self.sample()
        self.rss[30] *= 2
        self.sample(5.5)
        self.rss[30] = None
        self.sample(1.5)
        self.assertEqual(history.get("run")["peak_rss_mb"], 5.5)

    def test_a_run_in_its_own_unit_peaks_at_what_that_holds_and_any_other_at_its_trees_rss(self):
        self.children()
        root = self.proc.with_name("cgroup")
        self.enterContext(patch.dict(os.environ, AK_CGROUP_ROOT=str(root)))

        def hold(group):
            group.mkdir(parents=True)
            # Of the 90 MiB it holds 50 are file cache, which its reclaim frees; 20 are in swap.
            (group / "memory.current").write_text(str(90 << 20))
            (group / "memory.stat").write_text(f"active_file {20 << 20}\ninactive_file {30 << 20}\n")
            (group / "memory.swap.current").write_text(str(20 << 20))

        hold(root / "chosen-10-quick")    # its loop's chosen tests, which wait for room of their own
        for name, held in (("agentkit-run-run.service", 60), ("agentkit-run-run-2.scope", 60),
                           ("agentkit-run-run-of-another.service", 3.5), ("agentkit-seat-fix-api.scope", 3.5)):
            with self.subTest(name):
                hold(root / "runs.slice" / name)
                (self.proc / "10/cgroup").write_text(f"0::/runs.slice/{name}\n")
                self.assertEqual(history.sample_rss("run", 10), held)
        self.assertEqual(history.get("run")["peak_rss_mb"], 60)

    def test_confirm_children_without_listing_the_host_or_reading_other_processes(self):
        self.children()
        with patch.object(os, "listdir", wraps=os.listdir) as listed, \
                patch.object(os, "scandir", wraps=os.scandir) as scanned:
            reads = self.sample()
        self.assertCountEqual(reads, [20, 30, 40])
        for call in listed.call_args_list + scanned.call_args_list:
            self.assertNotEqual(Path(call.args[0]), self.proc)

    def test_kernel_without_children_lists_still_measures_the_tree(self):
        self.assertIn(50, self.sample())

    def test_exiting_thread_moves_child_to_an_already_read_list(self):
        self.children()
        tasks = self.proc / "20/task"
        worker = tasks / "21/children"
        listdir, read = os.listdir, Path.read_bytes

        def reparent(path):
            if path == worker:
                worker.replace(tasks / "20/children")
                worker.parent.rmdir()
                return b""  # The worker's already open list returns EOF.
            return read(path)

        with patch.object(os, "listdir", lambda path: sorted(listdir(path))), \
                patch.object(Path, "read_bytes", reparent):
            self.assertIn(50, self.sample())
        self.assertEqual(history.get("run")["peak_rss_mb"], 3.5)

    def test_subreaper_adopts_grandchild_after_its_own_lists_were_read(self):
        self.children()

        def exit_after_stat(pid, proc_root):
            stat = self.stat(pid, proc_root)
            if int(pid) == 20 and not stat.exited:
                # The zombie's empty list is still readable. Only the ancestor shows the move.
                (self.proc / "20/stat").write_text(stat_line(20, "worker", "Z", 10, 123))
                (self.proc / "20/task/21").rename(self.proc / "gone")
                (self.proc / "40/stat").write_text(stat_line(40, "worker", "S", 10, 123))
                (self.proc / "10/task/10/children").write_text("30 40 ")
            return stat

        with patch.object(host, "proc_stat", exit_after_stat):
            self.assertIn(50, self.sample())
        self.assertEqual(history.get("run")["peak_rss_mb"], 3.5)

    def test_one_bad_thread_list_discards_the_partial_tree_for_this_sample(self):
        self.children()
        path = self.proc / "20/task/21/children"
        path.unlink()
        self.assertIn(50, self.sample())
        path.mkdir()
        self.assertIn(50, self.sample())
        path.rmdir()
        for contents in ("bad", "4_0", "41", "50"):
            with self.subTest(contents=contents):
                path.write_text(contents)
                self.assertIn(50, self.sample())
        path.write_text("40 ")
        self.assertNotIn(50, self.sample())

    def test_empty_task_directory_cannot_prove_there_are_no_children(self):
        self.children()
        tasks = self.proc / "20/task"
        tasks.rename(tasks.with_name("gone"))
        tasks.mkdir()
        self.assertIn(50, self.sample())

    def test_no_proc_table_and_no_children_gives_no_sample(self):
        self.proc.rename(self.proc.with_name("gone"))
        self.assertIsNone(history.sample_rss("run", 10))
        self.assertIsNone(history.get("run")["peak_rss_mb"])


class SamplerDiskWrites(unittest.TestCase):
    def _env(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).absolute()
        proc, cg = root / "proc", root / "cgroup"
        proc.mkdir()
        cg.mkdir()
        self.enterContext(patch.object(host, "PROC", proc))
        self.enterContext(patch.dict(os.environ, AK_CGROUP_ROOT=str(cg)))
        return root, proc, cg

    def _place(self, proc, cg, pid, relative, io_stat=None):
        p = proc / str(pid)
        p.mkdir(parents=True, exist_ok=True)
        (p / "cgroup").write_text(f"0::{relative}\n")
        if io_stat is not None:
            group = cg / relative.lstrip("/")
            group.mkdir(parents=True, exist_ok=True)
            (group / "io.stat").write_text(io_stat)
            return group
        return None

    def _finish(self, run_id, *, pid=12345, log=None, interval=30, stops=1):
        sampler = history.Sampler(run_id, pid=pid, log=log, interval=interval)
        sampler.start()
        for _ in range(stops):
            sampler.stop()
        sampler.join(timeout=3)
        self.assertFalse(sampler.is_alive())
        return sampler

    def _checkpoints(self, sampler, count):
        with patch.object(sampler.stop_event, "wait", side_effect=[False] * count + [True]), \
                patch.object(history, "sample_rss") as rss, patch.object(history, "close_step") as step, \
                patch.object(run_storage, "time") as clock:
            clock.thread_time.return_value = clock.monotonic.return_value = 0
            sampler.run()
        self.assertEqual((rss.call_count, step.call_count), (count, count))

    def test_only_the_largest_combined_sample_reaches_the_file_log(self):
        self._env()
        log = Mock()
        samples = [(150, 1), OSError("interrupted"), None, (90, 85), (2, 160)]
        with patch.object(run_storage, "sample", side_effect=samples) as take:
            self._checkpoints(history.Sampler("acme", log=log), len(samples))
        self.assertEqual(take.call_count, len(samples))
        log.assert_not_called()
        log.file_only.assert_called_once()
        for token in ("sampled peak", "bytes", "run=90", "checkout=85", "total=175", "usable=3", "missed=2"):
            self.assertIn(token, log.file_only.call_args.args[0])

    def test_stop_and_both_budgets_cancel_the_walk_and_discard_a_late_result(self):
        self._env()
        for limit in ("cpu", "wall", "stop"):
            with self.subTest(limit):
                messages, polls = [], []
                sampler = history.Sampler("acme", pid=os.getpid(), log=messages.append, interval=0.001)

                def walk(run_id, *, cancelled):
                    clock = run_storage.time
                    if not polls:
                        clock.thread_time.return_value = 0.29
                        clock.monotonic.return_value = 0.99
                        polls.append(cancelled())
                        return 1, 2
                    if limit == "cpu":
                        clock.thread_time.return_value += 0.3
                    elif limit == "wall":
                        clock.monotonic.return_value += 1
                    else:
                        sampler.stop()
                    polls.append(cancelled())
                    return 100, 200

                with patch.object(run_storage, "sample", walk):
                    self._checkpoints(sampler, 2)
                self.assertEqual(polls, [False, True])
                self.assertEqual(len(messages), 1)
                self.assertIn("total=3 usable=1 missed=1", messages[0])

    def test_no_peak_without_a_sample_and_no_walk_for_other_processes_or_without_a_log(self):
        self._env()
        messages = []
        for pid, log, calls in ((None, messages.append, 1), (os.getpid() + 1, messages.append, 0), (None, None, 0)):
            with patch.object(run_storage, "sample", return_value=None) as take:
                self._checkpoints(history.Sampler("acme", pid=pid, log=log), 1)
            self.assertEqual(take.call_count, calls)
        self.assertEqual(messages, [])

    def test_failed_peak_log_leaves_cumulative_writes_intact(self):
        _, proc, cg = self._env()
        self._place(proc, cg, os.getpid(), "/runs.slice/agentkit-run-acme.scope", "8:0 wbytes=4096\n")
        messages = []

        def log(line):
            messages.append(line)
            if "sampled peak" in line:
                raise OSError("full")

        with patch.object(run_storage, "sample", side_effect=[RuntimeError(), (0, 0)]):
            self._checkpoints(history.Sampler("acme", log=log), 2)
        self.assertEqual(len(messages), 2)
        self.assertTrue(any("8:0=4096" in line for line in messages))
        self.assertTrue(any("total=0 usable=1 missed=1" in line for line in messages))

    def test_logs_once_at_stop_for_matching_units_and_default_pid(self):
        _, proc, cg = self._env()
        sample = "8:0 rbytes=99 wbytes=4096 rios=1\n259:1 wios=3 wbytes=8192 rbytes=8\n"
        for run_id, unit in (("acme", "agentkit-run-acme.scope"),
                             ("acme", "agentkit-run-acme-2.service"),
                             ("fix.api+1", "agentkit-run-fix.api+1-12.scope")):
            with self.subTest(run_id=run_id, unit=unit):
                self._place(proc, cg, 12345, f"/runs.slice/{unit}", sample)
                messages = []
                self._finish(run_id, pid=12345, log=messages.append, stops=2)
                self.assertEqual(len(messages), 1)
                for token in (unit, "cumulative", "bytes written", "8:0=4096", "259:1=8192"):
                    self.assertIn(token, messages[0])
                self.assertNotIn("12288", messages[0])     # never sums devices

        # Default pid reads the current process; periodic memory sampling stays intact.
        self._place(proc, cg, os.getpid(), "/runs.slice/agentkit-run-selfrun.scope", "8:0 wbytes=0\n")
        messages, ticked, event = [], [], history.threading.Event()
        with patch.object(history, "sample_rss", side_effect=lambda *a, **kw: (ticked.append(a), event.set())), \
                patch.object(history, "close_step") as close_step:
            sampler = history.Sampler("selfrun", log=messages.append, interval=0.005)
            sampler.start()
            self.assertTrue(event.wait(timeout=3))
            self.assertEqual(messages, [])     # no periodic write lines before stop
            sampler.stop()
            sampler.stop()
            sampler.join(timeout=3)
            self.assertFalse(sampler.is_alive())
            self.assertTrue(ticked and close_step.called)
        self.assertEqual(len(messages), 1)
        self.assertIn("agentkit-run-selfrun.scope", messages[0])
        self.assertIn("8:0=0", messages[0])

    def test_skips_foreign_unusable_and_absent_membership_shared_with_unit_mb(self):
        _, proc, cg = self._env()
        for rel in ("/runs.slice/agentkit-run-other.scope",
                    "/runs.slice/agentkit-run-fixXapi+1.scope",
                    "/runs.slice/agentkit-run-fix.api+1-extra.scope",
                    "/runs.slice/agentkit-run-fix.api+1.slice",
                    "/runs.slice/agentkit-run-fix.api+1.scope/child",
                    "/runs.slice/../agentkit-run-fix.api+1.scope",
                    "runs.slice/agentkit-run-fix.api+1.scope"):
            with self.subTest(rel=rel):
                self._place(proc, cg, 12345, rel)
                if rel.startswith("/") and ".." not in rel:
                    group = cg / rel.lstrip("/")
                    group.mkdir(parents=True, exist_ok=True)
                    (group / "io.stat").write_text("8:0 wbytes=4096\n")
                    (group / "memory.current").write_text(str(50 << 20))
                    (group / "memory.stat").write_text("active_file 0\ninactive_file 0\n")
                messages = []
                self._finish("fix.api+1", pid=12345, log=messages.append)
                self.assertEqual(messages, [])
                self.assertIsNone(history._unit_mb("fix.api+1", 12345))

        (proc / "12345/cgroup").unlink()
        messages = []
        self._finish("fix.api+1", pid=12345, log=messages.append)
        with patch.object(host, "process_cgroup", return_value="/runs.slice/agentkit-run-acme.scope\0"):
            self._finish("acme", pid=12345, log=messages.append)
            self.assertIsNone(history._unit_mb("acme", 12345))
        self.assertEqual(messages, [])

    def test_parses_only_unambiguous_decimal_wbytes_and_skips_uncertain_rows(self):
        _, proc, cg = self._env()
        mixed = "\n".join((
            "", "8:0 rbytes=100 rios=2", "8:1 wbytes=-1", "8:2 wbytes=+4096",
            "8:3 wbytes=4096.0", "8:4 wbytes=4_096", "8:5 wbytes=04096", "8:6 wbytes=0x10",
            "8:7 wbytes=", "8:8 wbytes", "8:9 wbytes=10 wbytes=20", "8:10 wbytes=\u0664\u0660",
            "8:11 wbytes=4096\r", "sda wbytes=4096", "08:12 wbytes=4096", "8:13:1 wbytes=4096",
            "8:14 wbytes=100", "8:14 wbytes=200", "8:15 wbytes=500", "8:15 rbytes=9",
            "0:0 dbytes=bad wbytes_extra=9 wbytes=0",
            "259:1 rbytes=77 wbytes=8192 cost.usage=3")) + "\n"
        group = self._place(proc, cg, 12345, "/runs.slice/agentkit-run-acme.scope", mixed)
        messages = []
        self._finish("acme", pid=12345, log=messages.append)
        self.assertEqual(messages, [
            "disk writes (agentkit-run-acme.scope, cumulative bytes written): 0:0=0 259:1=8192"])
        for bad in ("", "8:0 rbytes=10\n", "8:0 wbytes=-5\n"):
            (group / "io.stat").write_text(bad)
            messages = []
            self._finish("acme", pid=12345, log=messages.append)
            self.assertEqual(messages, [])

    def test_ignores_symlinks_nonregular_control_files_and_exceptions(self):
        root, proc, cg = self._env()
        real = root / "outside.stat"
        real.write_text("8:0 wbytes=4096\n")
        group = self._place(proc, cg, 12345, "/runs.slice/agentkit-run-acme.scope", "8:0 wbytes=1\n")
        io_stat, messages = group / "io.stat", []

        for setup in (
                lambda: (io_stat.unlink(), io_stat.symlink_to(real)),
                lambda: (io_stat.unlink(), os.mkfifo(io_stat)),
                lambda: (io_stat.unlink(), io_stat.mkdir()),
                lambda: (io_stat.rmdir(), io_stat.write_bytes(b"\xff\xfe8:0 wbytes=4096\n")),
                lambda: io_stat.unlink()):
            setup()
            self._finish("acme", pid=12345, log=messages.append)
            self.assertEqual(messages, [])

        target = root / "real-unit"
        target.mkdir()
        (target / "io.stat").write_text("8:0 wbytes=4096\n")
        group.rmdir()
        group.symlink_to(target)
        self._finish("acme", pid=12345, log=messages.append)
        self.assertEqual(messages, [])

        group.unlink()
        group.mkdir()
        io_stat.write_text("8:0 wbytes=4096\n")
        self._finish("acme", pid=12345, log=lambda _line: (_ for _ in ()).throw(OSError(28, "full")))
        with patch.object(host, "process_cgroup", side_effect=RuntimeError("boom")):
            self._finish("acme", pid=12345, log=messages.append)
        self.assertEqual(messages, [])

        # Named pipe at log.txt (reader gone, or stdout is that full FIFO) never blocks stopping.
        from contextlib import nullcontext, redirect_stdout
        from agentkit import gitcall
        fifo = root / "log.txt"
        os.mkfifo(fifo)
        log = gitcall.logger(root)
        for same in (False, True):
            reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
            try:
                with (fifo.open("a") if same else nullcontext()) as out, \
                        (redirect_stdout(out) if same else nullcontext()):
                    if not same:
                        os.close(reader)
                        reader = -1
                    self._finish("acme", pid=12345, log=log)
            finally:
                if reader >= 0:
                    os.close(reader)

    def test_full_detached_stdout_log_keeps_clean_process_exit(self):
        if not os.path.exists("/dev/full"):
            self.skipTest("/dev/full unavailable")
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).absolute()
        unit = root / "agentkit-run-acme.scope"
        unit.mkdir()
        (unit / "io.stat").write_text("8:0 wbytes=4096\n")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        env["AK_CGROUP_ROOT"] = str(root)
        script = (
            "import os, sys; from pathlib import Path; from agentkit import gitcall, history, host\n"
            "run = Path(sys.argv[1]); gitcall.run_streams(run)\n"
            "assert gitcall.log_is_stdout(run) == (sys.argv[2] == '1')\n"
            "host.PROC = run / 'proc'; proc = host.PROC / str(os.getpid()); proc.mkdir(parents=True)\n"
            "(proc / 'cgroup').write_text('0::/agentkit-run-acme.scope\\n')\n"
            "s = history.Sampler('acme', log=gitcall.logger(run)); s.start(); s.stop(); s.join(3)\n"
            "assert not s.is_alive()\n")
        expected = "disk writes (agentkit-run-acme.scope, cumulative bytes written): 8:0=4096"
        log_file = root / "log.txt"
        for flag, setup, stdout_path, check_file in (
                ("1", lambda: None, log_file, True),
                ("1", lambda: (log_file.unlink(), log_file.symlink_to("/dev/full")), "/dev/full", False),
                ("0", lambda: (log_file.unlink(), log_file.touch()), "/dev/full", True)):
            setup()
            with open(stdout_path, "wb") as out:
                done = subprocess.run([sys.executable, "-B", "-c", script, str(root), flag],
                                      cwd=Path(__file__).resolve().parents[1], env=env,
                                      stdout=out, stderr=subprocess.PIPE, text=True, timeout=30)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            if check_file:
                self.assertIn(expected, log_file.read_text())


class RunStorageTreeBytes(unittest.TestCase):
    _listdir = staticmethod(os.listdir)

    def _tmp(self):
        return Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def _fds(self):
        return len(self._listdir("/proc/self/fd"))

    def _measure(self, tree, *, mount=..., cancelled=lambda: False, open_fn=os.open, close_fn=os.close):
        fd = open_fn(tree, retention.read_flags(directory=True))
        try:
            before = self._fds()
            result = run_storage.tree_bytes(
                fd, retention.mount_id(fd) if mount is ... else mount, cancelled)
            self.assertEqual(self._fds(), before)
            os.fstat(fd)  # Borrowed root descriptor stays open on every exit.
            return result
        finally:
            close_fn(fd)

    def _statx(self, answer, *, blocks=None):
        """Stand in for libc's statx on any host: `answer(fd)` is (result, returned mask, mount ID)."""
        real_fstat = os.fstat
        def call(fd, path, flags, mask, out):
            self.assertEqual((path, flags, mask), (b"", 0x1000, 0x1405))
            result, returned, mount = answer(fd)
            info = real_fstat(fd)
            # Write the Linux layout independently of the sampler's ctypes fields.
            struct.pack_into("=I", out, 0, returned)
            struct.pack_into("=I", out, 0x10, info.st_nlink)
            struct.pack_into("=H", out, 0x1c, info.st_mode)
            struct.pack_into("=q", out, 0x30, info.st_blocks if blocks is None else blocks)
            struct.pack_into("=Q", out, 0x90, mount)
            return result
        return patch.object(run_storage, "_statx", return_value=call)

    @contextmanager
    def _mounts(self, answer, direct):
        """Answer mount IDs from statx, or from the fallback behind a statx without the field."""
        with self._statx(lambda f: (0, 0x1000, answer(f)) if direct else (0, 0, 0)), \
                patch.object(retention, "mount_id", side_effect=AssertionError("proc read") if direct else answer):
            yield

    def _populated_tree(self):
        tree = self._tmp() / "acme"
        (tree / "sub").mkdir(parents=True)
        files = [d / f"f{i}" for d in (tree, tree / "sub") for i in range(20)]
        for p in files:
            p.write_bytes(b"x" * 4096)
        return tree, files, sum(p.lstat().st_blocks * 512 for p in files)

    def test_one_report_can_cover_mount_and_allocation(self):
        tree, files, expected = self._populated_tree()
        entries = [p.lstat().st_ino for p in [*files, tree / "sub"]]
        mount, real_fstat = 1 << 35, os.fstat

        def record(fd, calls):
            info = real_fstat(fd)
            if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_PATH:
                calls.append(info.st_ino)
            return info

        def answer(fd):
            record(fd, reports)
            return 0, mask, mount

        for mask in (0x1405, 0x1404, 0x1401, 0x1005, 0x405, 0x5405):
            reports, stats = [], []
            with self.subTest(mask=hex(mask)), self._statx(answer), \
                    patch.object(os, "fstat", lambda fd: record(fd, stats)), \
                    patch.object(retention, "mount_id", return_value=mount) as fallback:
                self.assertEqual(self._measure(tree, mount=mount), expected)
                self.assertCountEqual(reports, entries)
                self.assertCountEqual(stats, [] if mask == 0x1405 else entries)
                self.assertEqual(fallback.called, mask in (0x405, 0x5405))

        target = files[-1].stat()
        for mask in (0x1405, 0x1005):
            with self.subTest(foreign=hex(mask)), self._statx(lambda fd: (
                    0, mask, mount + os.path.samestat(real_fstat(fd), target))), \
                    patch.object(retention, "mount_id", side_effect=AssertionError("proc read")):
                self.assertIsNone(self._measure(tree, mount=mount))
        for blocks in (-1, 1 << 32):
            with self.subTest(blocks=blocks), self._statx(lambda fd: (0, 0x1405, mount), blocks=blocks):
                self.assertEqual(self._measure(tree, mount=mount), None if blocks < 0 else len(files) * blocks * 512)

    def test_a_mount_report_on_the_open_entry_spares_a_proc_file_per_name(self):
        tree, files, expected = self._populated_tree()
        real_mount = retention.mount_id
        fd = os.open(tree, retention.read_flags(directory=True))
        self.addCleanup(os.close, fd)
        mount = real_mount(fd)
        with self._statx(lambda _f: (0, 0x1fff, mount)), \
                patch("builtins.open", side_effect=AssertionError("proc read")):
            self.assertEqual(self._measure(tree, mount=mount), expected)
        # Root, each entry and the reopened directory fall back; no unusable answer is believed.
        looked_up = len(files) + 3
        for name, answer in (("failed", (-1, 0x1000)), ("no field", (0, 0x7ff)),
                             ("unique", (0, 0x4000)), ("ambiguous", (0, 0x5000))):
            with self.subTest(name), self._statx(lambda _f: (*answer, mount + 1)), \
                    patch.object(retention, "mount_id", side_effect=real_mount) as proof:
                self.assertEqual(self._measure(tree, mount=mount), expected)
                self.assertEqual(proof.call_count, looked_up)
            for kw in ({"return_value": None}, {"side_effect": OSError("unknown mount")}):
                with self.subTest(name, **kw), self._statx(lambda _f: (*answer, mount)), \
                        patch.object(retention, "mount_id", **kw):
                    self.assertIsNone(self._measure(tree, mount=mount))
        self.addCleanup(run_storage._statx.cache_clear)
        for kw in ({"return_value": object()}, {"side_effect": OSError("no libc")}):
            run_storage._statx.cache_clear()
            with self.subTest("absent", **kw), patch.object(ctypes, "CDLL", **kw), \
                    patch.object(retention, "mount_id", side_effect=real_mount) as proof:
                self.assertEqual(self._measure(tree, mount=mount), expected)
                self.assertEqual(proof.call_count, looked_up)
        # The host's own statx, where it has one, names the same mount as the fallback.
        run_storage._statx.cache_clear()
        self.assertEqual((ctypes.sizeof(run_storage._Statx), run_storage._Statx.mnt_id.offset), (256, 0x90))
        report = run_storage._mount_report(fd)
        if report is not None:
            self.assertEqual(report.mnt_id, mount)

    def test_counts_single_link_regular_files_and_skips_others_without_atime_change(self):
        root = self._tmp()
        tree, nested = root / "acme", root / "acme" / "a" / "b"
        nested.mkdir(parents=True)
        outside, own1, own2, mode0 = root / "out", tree / "own1", nested / "own2", nested / "mode0"
        shared = tree / "shared_a"
        for p, n in ((outside, 8192), (own1, 12288), (own2, 4096), (mode0, 4096), (shared, 8192), (tree / "empty", 0)):
            p.write_bytes(b"x" * n)
        os.chmod(mode0, 0)
        self.addCleanup(os.chmod, mode0, 0o600)
        sparse = tree / "sparse"
        with sparse.open("wb") as fh:
            fh.truncate(1 << 28)
        (tree / "link_out").hardlink_to(outside)
        (nested / "shared_b").hardlink_to(shared)
        for name, dst in (("sym_file", outside), ("sym_loop", tree), ("sym_dangling", root / "gone")):
            (tree / name).symlink_to(dst)
        os.mkfifo(tree / "pipe")
        old, checked = (1_000_000_000, 1_000_000_000), (tree, tree / "a", nested, own1, own2, mode0)
        for p in checked:
            os.utime(p, old)
        expected, seen_flags, real_open = sum(p.lstat().st_blocks * 512 for p in (own1, own2, mode0, sparse)), [], os.open
        with patch.object(os, "open", side_effect=lambda p, f, *a, **kw: (
                seen_flags.append((p, f)), real_open(p, f, *a, **kw))[1]), \
                patch.object(os, "listdir", side_effect=AssertionError("must stream")):
            got = self._measure(tree, open_fn=real_open)
        self.assertEqual(got, expected)
        dir_flags, path_flags = retention.read_flags(directory=True), os.O_PATH | os.O_NOFOLLOW
        self.assertTrue(seen_flags and all(f == (dir_flags if n == "." else path_flags) for n, f in seen_flags))
        self.assertTrue(all(p.lstat().st_atime == old[0] for p in checked))
        (root / "empty_dir").mkdir()
        self.assertEqual(self._measure(root / "empty_dir"), 0)

    def test_rejects_wrong_or_missing_mount_and_invalid_root_descriptors(self):
        root = self._tmp()
        tree, child = root / "tree", root / "tree" / "sub"
        child.mkdir(parents=True)
        reg, sym, fifo = tree / "file", tree / "sym", tree / "pipe"
        reg.write_bytes(b"a" * 8192)
        sym.symlink_to(reg)
        os.mkfifo(fifo)
        expected = reg.lstat().st_blocks * 512
        fd = os.open(tree, retention.read_flags(directory=True))
        try:
            actual = retention.mount_id(fd)
            for bad in (actual + 1, None, True, False):
                with patch.object(os, "scandir", side_effect=AssertionError("must not scan")):
                    self.assertIsNone(run_storage.tree_bytes(fd, bad, lambda: False))
            with patch.object(retention, "read_flags", side_effect=OSError("no O_NOATIME")):
                self.assertIsNone(run_storage.tree_bytes(fd, actual, lambda: False))
        finally:
            os.close(fd)
        with self._statx(lambda _f: (0, 0, 0)), \
                patch.object(retention, "mount_id", side_effect=FileNotFoundError("no proc")):
            self.assertIsNone(self._measure(tree, mount=actual))
        real_mount = retention.mount_id
        for direct in (True, False):
            with self._mounts(real_mount, direct):
                self.assertEqual(self._measure(tree, mount=actual), expected)
            # The second look at a directory is at its reopened descriptor.
            for target, look in ((tree, 1), (reg, 1), (child, 1), (sym, 1), (fifo, 1), (child, 2)):
                st, seen = target.lstat(), []
                def foreign(f):
                    if os.path.samestat(os.fstat(f), st):
                        seen.append(f)
                        return actual + (len(seen) == look)
                    return actual
                with self.subTest(target=target.name, look=look, direct=direct), self._mounts(foreign, direct):
                    self.assertIsNone(self._measure(tree, mount=actual))
                    self.assertEqual(len(seen), look)
        self.assertEqual(self._measure(tree), expected)
        for path, flags in ((reg, os.O_RDONLY | os.O_NOFOLLOW),
                            (tree, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)):
            bad_fd = os.open(path, flags)
            try:
                self.assertIsNone(run_storage.tree_bytes(bad_fd, retention.mount_id(bad_fd), lambda: False))
                os.fstat(bad_fd)
            finally:
                os.close(bad_fd)
        for bad_fd in (-1, True):
            self.assertIsNone(run_storage.tree_bytes(bad_fd, 1, lambda: False))

    def test_cancellation_streams_flat_directory_and_bounds_descriptors(self):
        root = self._tmp()
        flat = root / "flat"
        flat.mkdir()
        for i in range(40):
            (flat / f"f{i}").write_bytes(b"a" * 4096)
        for i in range(15):
            (flat / f"d{i}").mkdir()
            (flat / f"d{i}" / "leaf").write_bytes(b"b" * 4096)
        with patch.object(os, "scandir", side_effect=AssertionError("must not scan")):
            self.assertIsNone(self._measure(flat, cancelled=lambda: True))
        polls, opened, real_open = [0], [0], os.open
        with patch.object(os, "open", side_effect=lambda *a, **kw: (
                opened.__setitem__(0, opened[0] + 1), real_open(*a, **kw))[1]):
            self.assertIsNone(self._measure(
                flat, open_fn=real_open,
                cancelled=lambda: (polls.__setitem__(0, polls[0] + 1) or polls[0] > 4)))
        self.assertLess(opened[0], 10)
        deep = root / "deep"
        cur = deep / "l0/l1/l2/l3/l4/l5"
        cur.mkdir(parents=True)
        (cur / "data").write_bytes(b"c" * 4096)
        deep_polls = [0]
        self.assertIsNone(self._measure(deep, cancelled=lambda: (
            deep_polls.__setitem__(0, deep_polls[0] + 1) or deep_polls[0] > 5)))
        before_fds, peak_delta = self._fds(), [0]
        with patch.object(os, "open", side_effect=lambda *a, **kw: (
                f := real_open(*a, **kw), peak_delta.__setitem__(
                    0, max(peak_delta[0], self._fds() - before_fds)))[0]):
            self.assertGreater(self._measure(flat), 0)
        self.assertLessEqual(peak_delta[0], 8)
        for first in (True, False):
            skip = iter([] if first else [True])
            self.assertIsNone(self._measure(flat, cancelled=lambda s=skip: (
                False if next(s, False) else (_ for _ in ()).throw(NotADirectoryError("stop")))))

    def test_vanishing_entries_unreadable_directory_failure_and_retry(self):
        root = self._tmp()
        tree, sub = root / "tree", root / "tree" / "sub"
        (sub / "leaf").mkdir(parents=True)
        keep, vanish, vanish_dir = sub / "keep", tree / "vanish", tree / "vanish_dir"
        keep.write_bytes(b"k" * 8192)
        vanish.write_bytes(b"v" * 4096)
        vanish_dir.mkdir()
        expected, real_open, real_close, real_fstat = keep.lstat().st_blocks * 512, os.open, os.close, os.fstat
        vdir_stat, hit = vanish_dir.lstat(), set()

        def drop_mid_walk(path, flags, *a, **kw):
            if path == "vanish" and "file" not in hit:
                hit.add("file")
                vanish.unlink()
            elif path == "." and kw.get("dir_fd") is not None and os.path.samestat(
                    real_fstat(kw["dir_fd"]), vdir_stat):
                hit.add("dir")
                raise FileNotFoundError("vanished dir")
            return real_open(path, flags, *a, **kw)

        with patch.object(os, "open", side_effect=drop_mid_walk):
            self.assertEqual(self._measure(tree), expected)
        self.assertEqual(hit, {"file", "dir"})
        os.chmod(sub, 0)
        self.addCleanup(lambda: sub.exists() and os.chmod(sub, 0o700))
        self.assertIsNone(self._measure(tree))
        os.chmod(sub, 0o700)
        self.assertEqual(self._measure(tree), expected)
        with patch.object(os, "open", side_effect=lambda p, f, *a, **kw: (
                (_ for _ in ()).throw(OSError(5, "EIO")) if p == "keep" else real_open(p, f, *a, **kw))):
            self.assertIsNone(self._measure(tree))
        self.assertEqual(self._measure(tree), expected)
        keep_stat = keep.lstat()
        bad_stat = type("BadStat", (), {"__getattr__": lambda self, n: getattr(keep_stat, n), "st_blocks": -1})()
        with patch.object(run_storage, "_statx", return_value=None), patch.object(os, "fstat", side_effect=lambda f: (
                bad_stat if os.path.samestat(st := real_fstat(f), keep_stat) else st)):
            self.assertIsNone(self._measure(tree))
        # Close errors during descent or cancellation still unwind every owned handle.
        leaf, leaf_stat = sub / "leaf", (sub / "leaf").lstat()
        for cancel in (False, True):
            failed = []
            def fail_close(f, c=cancel):
                hit_close = (not failed and bool(fcntl.fcntl(f, fcntl.F_GETFL) & os.O_PATH) != c
                             and os.path.samestat(real_fstat(f), leaf_stat))
                real_close(f)
                if hit_close:
                    failed.append(f)
                    raise OSError(5, "close EIO")
            stop = lambda c=cancel: c and any(
                os.readlink(f"/proc/self/fd/{n}") == str(leaf)
                for n in os.listdir("/proc/self/fd") if os.path.lexists(f"/proc/self/fd/{n}"))
            with patch.object(os, "close", side_effect=fail_close):
                self.assertIsNone(self._measure(tree, cancelled=stop, close_fn=real_close))
            self.assertTrue(failed)


class RunStorageSample(unittest.TestCase):
    _listdir = staticmethod(os.listdir)

    def _setup(self, name="acme", **extra):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(config, "HOME", home))
        run, tree = config.RUNS / name, config.WT / name
        for d in (run, tree):
            d.mkdir(parents=True)
        state = run / "run.json"
        rec = {"run_id": name, "state": "running", "pid": os.getpid(), "worktree": str(tree), **extra}
        state.write_text(json.dumps(rec))
        return home, run, tree, state, rec

    def _sample(self, name="acme", **kw):
        before = len(self._listdir("/proc/self/fd"))
        got = run_storage.sample(name, **kw)
        self.assertEqual(len(self._listdir("/proc/self/fd")), before)
        return got

    def test_valid_paired_measurements_legacy_identity_large_receipt_and_atime(self):
        home, run, tree, state, rec = self._setup()
        review = run / "round-1" / "review-checkout"
        review.mkdir(parents=True)
        src, out = tree / "code", review / "copy"
        src.write_bytes(b"y" * 32768)
        out.write_bytes(b"z" * 12288)
        old, targets = 1_600_000_000, (home, config.RUNS, config.WT, run, tree, review, src, out, state)
        for p in targets:
            os.utime(p, (old, old))
        expected = ((out.stat().st_blocks + state.stat().st_blocks) * 512, src.stat().st_blocks * 512)
        opened, real_open = [], os.open
        with patch.object(host, "process_identity", side_effect=AssertionError("legacy skips lookup")), \
                patch.object(os, "open", side_effect=lambda p, f, *a, **kw: (
                    opened.append((p, f)), real_open(p, f, *a, **kw))[1]):
            self.assertEqual(self._sample(), expected)
        self.assertTrue(all(p.stat().st_atime == old for p in targets))
        file_reads = [p for p, f in opened if not (f & (os.O_PATH | os.O_DIRECTORY))]
        self.assertTrue(len(file_reads) == 1 and str(file_reads[0]).startswith("/proc/self/fd/"))
        identity = {"boot": "boot-1", "ticks": 12345}
        state.write_text(json.dumps({
            **rec, "repo": str(home / "code" / "acme"), "slot_waiting": False, "launch_pending": False,
            "scratch": False, "process_identity": identity, "extra_padding": "p" * 70_000}))
        self.assertGreater(state.stat().st_size, 65_926)
        with patch.object(host, "process_identity", return_value={**identity, "started_at": 1700000000.0}):
            self.assertEqual(self._sample(),
                             ((out.stat().st_blocks + state.stat().st_blocks) * 512, src.stat().st_blocks * 512))

    def test_rejects_invalid_receipt_fields_and_no_worktree(self):
        home, _run, tree, state, rec = self._setup()
        identity, pid = {"boot": "boot-1", "ticks": 12345}, os.getpid()
        bad_cases = (
            {"run_id": "other"}, {"state": "queued"}, {"state": "pass"},
            *({"pid": v} for v in (pid + 1, True, float(pid), str(pid))),
            *({"worktree": v} for v in (str(home), f"{tree}/", str(home / "runs/../wt/acme"))),
            *({"repo": v} for v in (str(tree), f"/{tree}", f"{tree}/", str(home / "runs/../wt/acme"))),
            *({"elapsed": v} for v in (float("nan"), float("inf"), -float("inf"))),
            *({k: v} for k in ("slot_waiting", "launch_pending", "scratch") for v in (True, 0, 0.0, None)),
            *({"process_identity": v} for v in (
                None, {}, {"boot": "", "ticks": 12345}, {"boot": " ", "ticks": 12345},
                {"boot": "boot-1", "ticks": True}, {"boot": "boot-1", "ticks": 12345.0},
                {"boot": "boot-1", "ticks": -1}, {"boot": "old", "ticks": 12345}, {"boot": "boot-1", "ticks": 12346})),
        )
        with patch.object(host, "process_identity", return_value=identity):
            for kw in bad_cases:
                with self.subTest(kw=kw):
                    state.write_text(json.dumps({**rec, **kw}))
                    self.assertIsNone(self._sample())
        state.write_text(json.dumps({**rec, "process_identity": identity}))
        with patch.object(host, "process_identity", return_value=None):
            self.assertIsNone(self._sample())

    def test_rejects_bad_paths_ids_symlinks_mounts_and_nonregular_receipts(self):
        home, run, tree, state, rec = self._setup()
        for bad_id in ("", " ", " acme", "acme\n", "a/b", "a\\b", ".", "..", "a\0b", 123):
            self.assertIsNone(self._sample(bad_id))
        for attr, val in (("HOME", Path("relative")), ("HOME", home / "runs/../runs"), ("HOME", None),
                          ("RUNS", home / "other"), ("WT", home / "other")):
            with patch.object(config, attr, val):
                self.assertIsNone(self._sample())
        actual, link = home / "real", home / "parent"
        actual.mkdir()
        link.symlink_to(actual, target_is_directory=True)
        with patch.object(config, "HOME", link / ".agentkit"):
            for d in (config.RUNS / "acme", config.WT / "acme"):
                d.mkdir(parents=True)
            (config.RUNS / "acme" / "run.json").write_text(json.dumps({**rec, "worktree": str(config.WT / "acme")}))
            os.utime(link, (1_600_000_000, 1_600_000_000), follow_symlinks=False)
            old_ns = link.lstat().st_atime_ns
            self.assertIsNone(self._sample())
            self.assertEqual(link.lstat().st_atime_ns, old_ns)
        real_mount = retention.mount_id
        for target in (config.RUNS, run, state, config.WT, tree):
            st = target.lstat()
            with patch.object(retention, "mount_id", side_effect=lambda f, s=st: (
                    real_mount(f) + int(os.path.samestat(os.fstat(f), s)))):
                self.assertIsNone(self._sample())
        with patch.object(retention, "mount_id", return_value=None):
            self.assertIsNone(self._sample())
        other = home / "outside.json"
        other.write_text(json.dumps(rec))
        state.unlink()
        for make, clean, reps in ((state.mkdir, state.rmdir, 10), (lambda: os.mkfifo(state), state.unlink, 1),
                                  (lambda: state.symlink_to(other), state.unlink, 1)):
            make()
            self.assertTrue(all(self._sample() is None for _ in range(reps)))
            clean()
        for raw in (b"{bad", b"\xff\xfe", b"[]", b"[" * 2000 + b"]" * 2000, b" " * (run_storage._RECEIPT_LIMIT + 1)):
            state.write_bytes(raw)
            self.assertIsNone(self._sample())
        state.write_text(json.dumps(rec))
        real_fstat, st_state = os.fstat, state.lstat()
        foreign = type("Foreign", (), {"__getattr__": lambda self, n: getattr(st_state, n), "st_uid": os.geteuid() + 1})()
        with patch.object(os, "fstat", side_effect=lambda f: (
                foreign if os.path.samestat(st := real_fstat(f), st_state) else st)):
            self.assertIsNone(self._sample())
        with patch.object(os, "read", return_value=b"x" * 65536):
            self.assertIsNone(self._sample())

    def test_cancellation_failures_and_retry(self):
        _home, run, tree, state, _rec = self._setup()
        sub, src, run_sub = tree / "sub", tree / "sub" / "code", run / "locked"
        for d in (sub, run_sub):
            d.mkdir()
        src.write_bytes(b"a" * 8192)
        expected, polls, pending, stop = (state.stat().st_blocks * 512, src.stat().st_blocks * 512), [0], [], [False]
        with patch.object(os, "open", side_effect=AssertionError("must not open when cancelled")):
            self.assertIsNone(self._sample(cancelled=lambda: True))
        self.assertIsNone(self._sample(cancelled=lambda: (polls.__setitem__(0, polls[0] + 1) or polls[0] > 2)))
        self.assertIsNone(self._sample(cancelled=lambda: (_ for _ in ()).throw(OSError("cancel boom"))))
        real_read, real_scan = os.read, os.scandir
        with patch.object(os, "read", side_effect=lambda fd, n: (
                (b := real_read(fd, n)), pending.append(True) if b else None)[0]):
            self.assertIsNone(self._sample(cancelled=lambda: bool(pending) and pending.pop()))
        def scan_eof_stop(fd):
            if not os.path.samestat(os.fstat(fd), tree.stat()):
                return real_scan(fd)
            def entries():
                with real_scan(fd) as lst:
                    yield from lst
                    stop[0] = True
            return entries()
        with patch.object(os, "scandir", side_effect=scan_eof_stop):
            self.assertIsNone(self._sample(cancelled=lambda: stop[0]))
        moved = tree.with_name("elsewhere")
        tree.rename(moved)
        tree.symlink_to(moved, target_is_directory=True)
        self.assertIsNone(self._sample())
        tree.unlink()
        moved.rename(tree)
        self.assertEqual(self._sample(), expected)
        for locked, mode in ((state, 0o600), (sub, 0o700), (run_sub, 0o700)):
            os.chmod(locked, 0)
            self.addCleanup(lambda p=locked, m=mode: p.exists() and os.chmod(p, m))
            self.assertIsNone(self._sample())
            os.chmod(locked, mode)
            self.assertEqual(self._sample(), expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
