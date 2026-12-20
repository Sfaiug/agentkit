"""host._ready counts distinct runnable threads in a readable sibling subtree only.

Offline: temporary cgroup trees and a stand-in /proc (host.PROC), with hooks on os.open,
_read_cgroup_file and proc_stat to trigger concurrent tree and thread changes.
"""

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


def stat_line(tid, state="R"):
    fields = [state, "1", "0", "0"] + ["0"] * 15 + ["123"] + ["0"] * 10
    return f"{tid} (worker) " + " ".join(fields) + "\n"


class CapacityThreadTree(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="thread-tree-")))
        self.proc, self.cg = self.root / "proc", self.root / "cg"
        for d in (self.proc, self.cg):
            d.mkdir()
        self.enterContext(patch.object(host, "PROC", self.proc))

    def task(self, *tids, state="R"):
        for tid in tids:
            path = self.proc / str(tid) / "task" / str(tid)
            path.mkdir(parents=True, exist_ok=True)
            (path / "stat").write_text(stat_line(tid, state))

    def fresh(self, tag):
        return self.root / f"{tag}-{os.urandom(3).hex()}"

    def group(self, path, threads=None):
        path.mkdir(parents=True, exist_ok=True)
        if threads is not None:
            body = threads if isinstance(threads, str) else "".join(f"{t}\n" for t in threads)
            (path / "cgroup.threads").write_text(body)
        return path

    def swap_link(self, path, target=None):
        moved = path.rename(self.fresh(f"moved-{path.name}"))
        path.symlink_to(moved if target is None else target)

    def chmod_cleanup(self, path, mode, restore=0o700):
        path.chmod(mode)
        self.addCleanup(path.chmod, restore)

    def test_distinct_runnable_threads_migration_and_injected_readings(self):
        sibling = self.group(self.cg / "sibling", [10, 11, 12, 13, 14, 15, 16])
        child = self.group(sibling / "child", [])
        leaf = self.group(sibling / "mid/leaf", [17, 17])     # mid has no cgroup.threads
        for tid, state in ((10, "R"), (11, "S"), (12, "D"), (13, "T"),
                           (14, "Z"), (15, "X"), (17, "R")):
            self.task(tid, state=state)
        self.task(16)
        (self.proc / "16/task/16/stat").write_text("16 (cut) R 1\n")
        ro = self.group(self.cg / "ro/worker", [10])
        self.chmod_cleanup(ro, 0o555)
        self.assertEqual((host._ready(sibling), host._ready(self.group(self.cg / "empty")),
                          host._ready(self.group(self.cg / "empty-file", "")),
                          host._ready(ro.parent)), (2, 0, 0, 1))

        real_stat = host.proc_stat
        def migrate(src, dst, tid_hit, *, wake=False):
            def hook(tid, proc_root=host.PROC):
                res = real_stat(tid, proc_root)
                if tid == str(tid_hit) and not (dst / "cgroup.threads").read_text():
                    if wake:
                        self.task(tid_hit, state="R")
                    (src / "cgroup.threads").write_text("")
                    (dst / "cgroup.threads").write_text(f"{tid_hit}\n")
                return res
            return hook

        with patch.object(host, "proc_stat", side_effect=migrate(sibling, child, 10)):
            self.assertEqual(host._ready(sibling), 2)
        for path, text in ((sibling, "11\n"), (child, ""), (leaf, "")):
            (path / "cgroup.threads").write_text(text)
        with patch.object(host, "proc_stat", side_effect=migrate(sibling, child, 11, wake=True)):
            self.assertEqual(host._ready(sibling), 1)
        c1, c2 = self.group(self.cg / "cross/a", [10]), self.group(self.cg / "cross/b", [])
        with patch.object(host, "proc_stat", side_effect=migrate(c1, c2, 10)):
            self.assertEqual(host._ready(c1.parent), 1)
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps({"cpus": 4, "cpu_wanted": 1})}), \
                patch.object(host, "_ready", side_effect=AssertionError("walked cgroups")):
            self.assertEqual(host.cpu_room(), 3)

    def test_permanent_directory_links_are_skipped(self):
        self.task(20, 21)
        outside = self.group(self.cg / "outside", [21])
        locked = self.group(self.cg / "locked", [21])
        self.chmod_cleanup(locked, 0)
        targets = (lambda s: s / "worker", lambda _: outside, lambda s: s,
                   lambda s: s.parent, lambda _: locked, lambda _: self.cg / "absent")
        for index, make_target in enumerate(targets):
            with self.subTest(index=index):
                sibling = self.group(self.cg / f"perm-{index}")
                self.group(sibling / "worker", [20])
                (sibling / "alias").symlink_to(make_target(sibling), target_is_directory=True)
                self.assertEqual(host._ready(sibling), 1)

    def test_listed_directory_replaced_or_unlinked_before_visit(self):
        self.task(30, 31)
        outside = self.group(self.cg / "outside", [31])
        real_read, real_open = host._read_cgroup_file, os.open
        mutations = {
            "link-outside": lambda c: self.swap_link(c, outside),
            "link-dangling": lambda c: self.swap_link(c, self.cg / "missing"),
            "new-dir": lambda c: (c.rename(self.fresh("old")), self.group(c, [31])),
            "file": lambda c: (shutil.rmtree(c), c.write_text("x\n")),
            "fifo": lambda c: (shutil.rmtree(c), os.mkfifo(c)),
            "removed": shutil.rmtree,
        }
        for kind, mutate in mutations.items():
            with self.subTest(kind=kind):
                sibling = self.group(self.cg / f"rep-{kind}", [30])
                child, done = self.group(sibling / "child", [31]), False
                def hook(fd, name, *, _c=child, _m=mutate):
                    nonlocal done
                    text = real_read(fd, name)
                    if not done:
                        done = True
                        _m(_c)
                    return text
                with patch.object(host, "_read_cgroup_file", side_effect=hook):
                    self.assertEqual(host._ready(sibling), 0)

        sibling = self.group(self.cg / "rep-unlinked", [30])
        child = self.group(sibling / "child")
        def open_then_rmdir(path, *args, **kw):
            fd = real_open(path, *args, **kw)
            if path == "child":
                child.rmdir()
            return fd
        with patch.object(host.os, "open", side_effect=open_then_rmdir):
            self.assertEqual(host._ready(sibling), 0)

    def test_child_or_root_mutated_while_reading_last_thread(self):
        self.task(40, 41)
        real_stat = host.proc_stat
        cases = {
            "rename-inside": lambda s, c: c.rename(s / "moved"),
            "rename-outside": lambda _, c: c.rename(self.fresh("out")),
            "swap-link": lambda _, c: self.swap_link(c),
            "swap-dir": lambda _, c: (c.rename(self.fresh("old")), self.group(c, [41])),
            "unlink-child": lambda _, c: shutil.rmtree(c),
            "root-rename": lambda s, _: s.rename(self.fresh("rmv")),
            "root-link": lambda s, _: self.swap_link(s),
        }
        for kind, mutate in cases.items():
            with self.subTest(kind=kind):
                sibling = self.group(self.cg / f"mut-{kind}", [40])
                child = self.group(sibling / "worker", [41])
                target = "40" if kind.startswith("root-") else "41"
                def hook(tid, proc_root=host.PROC, *, _s=sibling, _c=child, _t=target, _m=mutate):
                    res = real_stat(tid, proc_root)
                    if tid == _t:
                        _m(_s, _c)
                    return res
                with patch.object(host, "proc_stat", side_effect=hook):
                    self.assertEqual(host._ready(sibling), 0)

    def test_unreadable_child_invalid_root_and_broken_threads(self):
        self.task(50)
        for label, mode, rel in (("mode-0", 0, "bad"), ("exec-only", 0o111, "bad"),
                                 ("no-search", 0o444, "bad"), ("grandchild", 0, "mid/bad")):
            with self.subTest(unreadable=label):
                sibling = self.group(self.cg / f"unr-{label}")
                self.group(sibling / "good", [50])
                self.chmod_cleanup(self.group(sibling / rel, [50]), mode)
                self.assertEqual(host._ready(sibling), 0)

        real = self.group(self.cg / "real", [50])
        locked = self.group(self.cg / "root-locked", [50])
        link, reg, fifo = (self.cg / f"root-{n}" for n in ("link", "file", "fifo"))
        link.symlink_to(real)
        reg.write_text("x\n")
        os.mkfifo(fifo)
        self.chmod_cleanup(locked, 0)
        for bad_root in (link, f"{link}/", self.cg / "missing", reg, fifo, locked):
            with self.subTest(root=bad_root):
                self.assertEqual(host._ready(bad_root), 0)

        makers = {
            "link": lambda f: f.symlink_to(real / "cgroup.threads"), "fifo": os.mkfifo,
            "dir": Path.mkdir, "bad-utf8": lambda f: f.write_bytes(b"\xff\n"),
            "unreadable": lambda f: (f.write_text("50\n"), self.chmod_cleanup(f, 0, 0o600)),
            **{k: (lambda f, b=v: f.write_text(b)) for k, v in (
                ("alpha", "50\nbad\n"), ("traverse", "../50\n"), ("zero", "0\n"),
                ("leading-zero", "050\n"), ("neg", "-50\n"), ("underscore", "5_0\n"),
                ("nul", "50\x00\n"), ("unicode-digit", "\u00b2\n"), ("nbsp", "50\u00a050\n"))},
        }
        for label, make in makers.items():
            with self.subTest(threads=label):
                sibling = self.group(self.cg / f"thr-{label}")
                self.group(sibling / "good", [50])
                make(sibling / "cgroup.threads")
                self.assertEqual(host._ready(sibling), 0)

        sibling, real_read = self.group(self.cg / "thr-vanished", [50]), host._read_cgroup_file
        self.group(sibling / "good", [50])
        with patch.object(host, "_read_cgroup_file",
                          side_effect=lambda fd, n: ((sibling / "cgroup.threads").unlink(True),
                                                     real_read(fd, n))[1]):
            self.assertEqual(host._ready(sibling), 0)

    def test_descriptors_bounded_by_depth_and_released(self):
        fds = lambda: len(os.listdir("/proc/self/fd"))
        wide = self.group(self.cg / "wide")
        for i in range(40):
            self.task(100 + i)
            self.group(wide / f"w{i}", [100 + i])
        baseline, peak, calls, real_stat = fds(), 0, 0, host.proc_stat
        def track(tid, proc_root=host.PROC):
            nonlocal peak, calls
            calls += 1
            peak = max(peak, fds() - baseline)
            return real_stat(tid, proc_root)
        with patch.object(host, "proc_stat", side_effect=track):
            self.assertEqual(host._ready(wide), 40)
        self.assertEqual((calls, fds()), (40, baseline))
        self.assertLessEqual(peak, 4)

        deep = self.cg / "deep"
        cur = self.group(deep / "d0/d1/d2/d3/d4/d5", [100])
        for prep, want in ((lambda: None, 1), (lambda: cur.chmod(0), 0),
                           (lambda: (cur.chmod(0o700), self.group(cur, "x\n")), 0)):
            prep()
            self.assertEqual((host._ready(deep), fds()), (want, baseline))
        (cur / "cgroup.threads").write_text("100\n")
        with patch.object(host, "proc_stat", side_effect=RuntimeError("boom")), \
                self.assertRaises(RuntimeError):
            host._ready(deep)
        self.assertEqual(fds(), baseline)


if __name__ == "__main__":
    unittest.main(verbosity=2)
