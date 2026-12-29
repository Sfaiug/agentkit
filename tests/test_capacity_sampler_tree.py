"""A loop samples its whole process tree without reading the rest of the machine."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, history, host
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
