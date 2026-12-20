"""A process's /proc stat and statm are read in one place, host.py.

The stat fields are counted after the command name's last `)`, since the name may hold
anything. Offline: a fixture /proc tree under a temporary directory, and this process.
"""

import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentkit import host  # noqa: E402


def stat_line(pid, comm, state, ppid, start, session=0):
    fields = [state, str(ppid), "0", str(session)] + ["0"] * 15 + [str(start)] + ["0"] * 10
    return f"{pid} ({comm}) " + " ".join(fields) + "\n"


class ProcStat(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="proc-stat-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, pid, name, text):
        (self.root / str(pid)).mkdir(exist_ok=True)
        (self.root / str(pid) / name).write_text(text)

    def test_ready_scales_with_groups_not_thread_paths(self):
        group = self.root / "group"
        child = group / "below"
        child.mkdir(parents=True)
        (group / "cgroup.threads").write_text("7\n")
        (child / "cgroup.threads").write_text("8\n")
        for tid in range(7, 17):
            task = self.root / str(tid) / "task" / str(tid)
            task.mkdir(parents=True)
            state = "S" if tid % 2 else "R"
            (task / "stat").write_text(stat_line(tid, "api) job", state, 1, 123))
        with patch.object(host, "PROC", self.root), patch.object(host, "Path", wraps=Path) as paths:
            self.assertEqual(host._ready(group), {"8"})
            first = paths.call_count
            paths.reset_mock()
            # A second look sees new and vanished threads, still building paths by group.
            (self.root / "8/task/8/stat").unlink()
            (child / "cgroup.threads").write_text(" ".join(map(str, range(8, 17))))
            self.assertEqual(host._ready(group), {"10", "12", "14", "16"})
            self.assertEqual(paths.call_count, first)

    def test_ready_opens_each_thread_stat_once_without_a_file_object(self):
        group = self.root / "group"
        group.mkdir()
        (group / "cgroup.threads").touch()
        stats = []
        for tid, state in ((8, "R"), (9, "S"), (10, "R")):
            task = self.root / str(tid) / "task" / str(tid)
            task.mkdir(parents=True)
            stat = task / "stat"
            stats.append(stat)
            line = stat_line(tid, "name", state, 7, 123, 6).encode()
            stat.write_bytes(line.replace(b"name", b"api) S 9 (\xc3"))
            self.assertEqual(host.proc_stat(tid, task.parent), host.ProcStat(state, 7, 123, 6))

        # The group reader itself uses fdopen.
        with patch.object(host, "PROC", self.root), \
                patch.object(host, "_read_cgroup_file", return_value="8\n9\n10\n"), \
                patch.object(os, "open", wraps=os.open) as opened, \
                patch.object(os, "fdopen", wraps=os.fdopen) as fdopen, \
                patch.object(io, "FileIO", wraps=io.FileIO) as file_io, \
                patch("builtins.open", wraps=open) as streams:
            self.assertEqual(host._ready(group), {"8", "10"})
        streams.assert_not_called()
        fdopen.assert_not_called()
        file_io.assert_not_called()
        paths = [Path(call.args[0]) for call in opened.call_args_list]
        self.assertCountEqual([path for path in paths if path.name == "stat"], stats)

    def test_stats_survive_short_reads_and_close_on_error(self):
        self.write(42, "stat", stat_line(42, "task ) S 1", "R", 7, 123, 6))
        read = os.read
        with patch.object(os, "read", lambda fd, size: read(fd, 3)):
            self.assertEqual(host.proc_stat(42, self.root), host.ProcStat("R", 7, 123, 6))
        with patch.object(os, "read", side_effect=OSError) as failed:
            self.assertIsNone(host.proc_stat(42, self.root))
        with self.assertRaises(OSError):
            os.fstat(failed.call_args.args[0])

    def test_a_command_name_holding_spaces_and_parens_keeps_its_fields(self):
        self.write(41, "stat", stat_line(41, "x) S 9 (y", "R", 7, 12345, 40))
        self.assertEqual(host.proc_stat(41, self.root), host.ProcStat("R", 7, 12345, 40))
        self.assertFalse(host.proc_stat(41, self.root).exited)

    def test_a_command_name_cut_inside_a_character_keeps_its_fields(self):
        # Linux keeps 15 bytes of a name: of eight two-byte characters, half the last.
        line = stat_line(48, "name", "S", 7, 9).encode()
        line = line.replace(b"name", b"\xc3\xa9" * 7 + b"\xc3")
        (self.root / "48").mkdir()
        (self.root / "48" / "stat").write_bytes(line)
        self.assertEqual(host.proc_stat(48, self.root), host.ProcStat("S", 7, 9, 0))

    def test_a_zombie_or_a_dead_task_has_exited(self):
        for pid, state in ((42, "Z"), (43, "X")):
            self.write(pid, "stat", stat_line(pid, "gone", state, 1, 5))
            self.assertTrue(host.proc_stat(pid, self.root).exited)

    def test_a_missing_or_torn_stat_reads_none(self):
        self.write(44, "stat", "44 (cut) S 1 0\n")
        self.assertIsNone(host.proc_stat(44, self.root))
        self.assertIsNone(host.proc_stat(45, self.root))

    def test_stat_fields_keep_the_default_text_encoding(self):
        # A UTF-8 nonbreaking space before the parent pid is junk in the C locale.
        (self.root / "49").mkdir()
        line = stat_line(49, "worker", "R", "\u00a07", 123)
        (self.root / "49/stat").write_bytes(line.encode())
        with patch.object(host.locale, "getpreferredencoding", return_value="ascii"):
            self.assertIsNone(host.proc_stat(49, self.root))
        with patch.object(host.locale, "getpreferredencoding", return_value="utf-8"):
            self.assertEqual(host.proc_stat(49, self.root), host.ProcStat("R", 7, 123, 0))

    def test_resident_bytes_are_statm_pages(self):
        self.write(46, "statm", "100 25 3 1 0 20 0\n")
        self.assertEqual(host.resident_bytes(46, self.root), 25 * os.sysconf("SC_PAGE_SIZE"))
        self.assertIsNone(host.resident_bytes(47, self.root))

    def test_this_process_reads_its_parent_and_its_identity_start(self):
        stat = host.proc_stat(os.getpid())
        self.assertEqual((stat.ppid, stat.session), (os.getppid(), os.getsid(0)))
        self.assertEqual(host.process_identity(os.getpid())["ticks"], stat.start)


if __name__ == "__main__":
    unittest.main(verbosity=2)
