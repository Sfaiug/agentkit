"""A loop samples its whole process tree without reading the rest of the machine."""

import os
from pathlib import Path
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

        # Beside the runs' slice: the loop's quick tests, a group of its own that just ended, another run's.
        hold(root / "chosen-10-quick")
        (root / "chosen-10-ended").mkdir()
        hold(root / "chosen-101-quick")
        for name, held in (("agentkit-run-run.service", 120), ("agentkit-run-run-2.scope", 120),
                           ("agentkit-run-run-of-another.service", 3.5), ("agentkit-seat-fix-api.scope", 3.5)):
            with self.subTest(name):
                hold(root / "runs.slice" / name)
                (self.proc / "10/cgroup").write_text(f"0::/runs.slice/{name}\n")
                self.assertEqual(history.sample_rss("run", 10), held)
        self.assertEqual(history.get("run")["peak_rss_mb"], 120)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
