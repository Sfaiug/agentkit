"""host._ready returns distinct runnable threads in a readable sibling subtree only.

Offline: temporary cgroup trees and a stand-in /proc (host.PROC), with hooks on os.open,
_read_cgroup_file and proc_stat to trigger concurrent tree and thread changes.
"""

from contextlib import chdir
import errno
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


class CapacityThreadTree(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="thread-tree-")))
        self.proc, self.cg = self.group(self.root / "proc"), self.group(self.root / "cg")
        self.enterContext(patch.object(host, "PROC", self.proc))

    def task(self, *tids, state="R"):
        for tid in tids:
            path = self.proc / str(tid) / "task" / str(tid)
            path.mkdir(parents=True, exist_ok=True)
            (path / "stat").write_text(
                f"{tid} (worker) {state} 1 0 0 " + "0 " * 15 + "123 " + "0 " * 9 + "0\n")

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
        sibling = self.group(self.cg / "sibling", [0, 0, 10, 11, 12, 13, 14, 15, 16])
        child = self.group(sibling / "child", [])
        leaf = self.group(sibling / "mid/leaf", [17, 17])     # mid has no cgroup.threads
        for tid, state in ((0, "R"), *zip(range(10, 18), "RSDTZXRR")):
            self.task(tid, state=state)
        (self.proc / "16/task/16/stat").write_text("16 (cut) R 1\n")
        ro = self.group(self.cg / "ro/worker", [10])
        self.chmod_cleanup(ro, 0o555)
        self.assertEqual(host._ready(sibling), {"10", "17"})
        self.assertEqual(host._ready(self.group(self.cg / "empty")), set())
        self.assertEqual(host._ready(self.group(self.cg / "empty-file", "")), set())
        self.assertEqual(host._ready(ro.parent), {"10"})

        real_stat = host.proc_stat
        def migrate(src, dst, tid_hit, *, wake=False):
            def hook(tid, proc_root=host.PROC):
                res = real_stat(tid, proc_root)
                if tid == str(tid_hit) and not (dst / "cgroup.threads").read_text():
                    wake and self.task(tid_hit, state="R")
                    (src / "cgroup.threads").write_text("")
                    (dst / "cgroup.threads").write_text(f"{tid_hit}\n")
                return res
            return hook
        with patch.object(host, "proc_stat", side_effect=migrate(sibling, child, 10)):
            self.assertEqual(host._ready(sibling), {"10", "17"})
        for path, text in ((sibling, "11\n"), (child, ""), (leaf, "")):
            (path / "cgroup.threads").write_text(text)
        c1, c2 = self.group(self.cg / "cross/a", [10]), self.group(self.cg / "cross/b", [])
        for target, src, dst, tid, wake in ((sibling, sibling, child, 11, True), (c1.parent, c1, c2, 10, False)):
            with patch.object(host, "proc_stat", side_effect=migrate(src, dst, tid, wake=wake)):
                self.assertEqual(host._ready(target), {str(tid)})
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps({"cpus": 4, "cpu_wanted": 1})}), \
                patch.object(host, "_ready", side_effect=AssertionError("walked cgroups")):
            self.assertEqual(host.cpu_room(), 3)

    def test_permanent_directory_links_are_skipped(self):
        self.task(20, 21)
        outside, locked = self.group(self.cg / "outside", [21]), self.group(self.cg / "locked", [21])
        self.chmod_cleanup(locked, 0)
        targets = (lambda s: s / "worker", lambda _: outside, lambda s: s,
                   lambda s: s.parent, lambda _: locked, lambda _: self.cg / "absent")
        for index, make_target in enumerate(targets):
            with self.subTest(index=index):
                sibling = self.group(self.cg / f"perm-{index}")
                self.group(sibling / "worker", [20])
                (sibling / "alias").symlink_to(make_target(sibling), target_is_directory=True)
                self.assertEqual(host._ready(sibling), {"20"})

    def test_listed_directory_replaced_or_unlinked_before_visit(self):
        self.task(30, 31)
        outside = self.group(self.cg / "outside", [31])
        real_read, real_open = host._read_cgroup_file, os.open
        mutations = {
            "link-outside": lambda c: self.swap_link(c, outside), "removed": shutil.rmtree,
            "link-dangling": lambda c: self.swap_link(c, self.cg / "missing"),
            "new-dir": lambda c: (c.rename(self.fresh("old")), self.group(c, [31])),
            "file": lambda c: (shutil.rmtree(c), c.write_text("x\n")),
            "fifo": lambda c: (shutil.rmtree(c), os.mkfifo(c)),
        }
        for kind, mutate in mutations.items():
            with self.subTest(kind=kind):
                sibling = self.group(self.cg / f"rep-{kind}", [30])
                child, once = self.group(sibling / "child", [31]), [mutate]
                with patch.object(host, "_read_cgroup_file",
                                  side_effect=lambda fd, n, _c=child, _o=once: (
                                      real_read(fd, n), _o and _o.pop()(_c))[0]):
                    self.assertEqual(host._ready(sibling), set())

        sibling = self.group(self.cg / "rep-unlinked", [30])
        child = self.group(sibling / "child")
        with patch.object(host.os, "open", side_effect=lambda p, *a, **k: (
                real_open(p, *a, **k), p == "child" and child.rmdir())[0]):
            self.assertEqual(host._ready(sibling), set())

    def test_child_or_root_mutated_while_reading_last_thread(self):
        self.task(40, 41)
        real_stat = host.proc_stat
        cases = {
            "rename-inside": lambda s, c: c.rename(s / "moved"),
            "rename-outside": lambda _, c: c.rename(self.fresh("out")),
            "swap-link": lambda _, c: self.swap_link(c), "unlink-child": lambda _, c: shutil.rmtree(c),
            "swap-dir": lambda _, c: (c.rename(self.fresh("old")), self.group(c, [41])),
            "root-rename": lambda s, _: s.rename(self.fresh("rmv")),
            "root-link": lambda s, _: self.swap_link(s),
        }
        for kind, mutate in cases.items():
            with self.subTest(kind=kind):
                sibling = self.group(self.cg / f"mut-{kind}", [40])
                child = self.group(sibling / "worker", [41])
                target = "40" if kind.startswith("root-") else "41"
                with patch.object(host, "proc_stat", side_effect=lambda tid, r=host.PROC,
                                  _s=sibling, _c=child, _t=target, _m=mutate: (
                                      real_stat(tid, r), tid == _t and _m(_s, _c))[0]):
                    self.assertEqual(host._ready(sibling), set())

    def test_unreadable_child_invalid_root_and_broken_threads(self):
        self.task(50)
        for label, mode, rel in (("mode-0", 0, "bad"), ("exec-only", 0o111, "bad"),
                                 ("no-search", 0o444, "bad"), ("grandchild", 0, "mid/bad")):
            with self.subTest(unreadable=label):
                sibling = self.group(self.cg / f"unr-{label}")
                self.group(sibling / "good", [50])
                self.chmod_cleanup(self.group(sibling / rel, [50]), mode)
                self.assertEqual(host._ready(sibling), set())

        real, locked = self.group(self.cg / "real", [50]), self.group(self.cg / "root-locked", [50])
        link, reg, fifo = (self.cg / f"root-{n}" for n in ("link", "file", "fifo"))
        link.symlink_to(real)
        reg.write_text("x\n")
        os.mkfifo(fifo)
        self.chmod_cleanup(locked, 0)
        with chdir(real):
            self.assertEqual([host._ready(p) for p in (".", "", b"")], [{"50"}, set(), set()])
        for bad_root in (link, f"{link}/", self.cg / "missing", reg, fifo, locked):
            with self.subTest(root=bad_root):
                self.assertEqual(host._ready(bad_root), set())

        real_open, seen = os.open, []
        with self.subTest("open-flags"):
            with patch.object(host.os, "open", side_effect=lambda p, f, *a, **k: (
                    os.fspath(p) == "cgroup.threads" and seen.append((f, k.get("dir_fd"))),
                    real_open(p, f, *a, **k))[1]):
                self.assertEqual(host._ready(real), {"50"})
            self.assertEqual([(f & (os.O_NONBLOCK | os.O_NOFOLLOW), fd is not None) for f, fd in seen],
                             [(os.O_NONBLOCK | os.O_NOFOLLOW, True)])

        makers = {
            "link": lambda f: f.symlink_to(real / "cgroup.threads"), "dir": Path.mkdir,
            "bad-utf8": lambda f: f.write_bytes(b"\xff\n"),
            "unreadable": lambda f: (f.write_text("50\n"), self.chmod_cleanup(f, 0, 0o600)),
            **{repr(b): (lambda f, b=b: f.write_text(b)) for b in (
                "50\nbad\n", "../50\n", "00\n", "050\n", "-50\n",
                "5_0\n", "50\x00\n", "\u00b2\n", "50\u00a050\n")},
        }
        for index, (label, make) in enumerate(makers.items()):
            with self.subTest(threads=label):
                sibling = self.group(self.cg / f"thr-{index}")
                self.group(sibling / "good", [50])
                make(sibling / "cgroup.threads")
                self.assertEqual(host._ready(sibling), set())

        sibling, real_read = self.group(self.cg / "thr-vanished", [50]), host._read_cgroup_file
        self.group(sibling / "good", [50])
        with patch.object(host, "_read_cgroup_file", side_effect=lambda fd, n: (
                (sibling / "cgroup.threads").unlink(True), real_read(fd, n))[1]):
            self.assertEqual(host._ready(sibling), set())

    def test_descriptors_bounded_by_depth_and_released(self):
        fds = lambda: len(os.listdir("/proc/self/fd"))
        wide = self.group(self.cg / "wide")
        self.task(*range(100, 140))
        for i in range(40):
            self.group(wide / f"w{i}", [100 + i])
        baseline, peak, calls, real_stat = fds(), 0, 0, host.proc_stat
        def track(tid, proc_root=host.PROC):
            nonlocal peak, calls
            calls, peak = calls + 1, max(peak, fds() - baseline)
            return real_stat(tid, proc_root)
        with patch.object(host, "proc_stat", side_effect=track):
            self.assertEqual(len(host._ready(wide)), 40)
        self.assertEqual((calls, fds()), (40, baseline))
        self.assertLessEqual(peak, 4)

        deep = self.cg / "deep"
        cur = self.group(deep.joinpath(*(f"d{i}" for i in range(35))), [100])
        for prep, want in ((lambda: None, 1), (lambda: self.chmod_cleanup(cur, 0), 0),
                           (lambda: (cur.chmod(0o700), self.group(cur, "x\n")), 0)):
            prep()
            self.assertEqual((len(host._ready(deep)), fds()), (want, baseline))
        self.group(cur, [100])
        depth, frame, old_limit = 0, sys._getframe(), sys.getrecursionlimit()
        while frame:
            depth, frame = depth + 1, frame.f_back
        try:
            sys.setrecursionlimit(depth + 20)
            got = len(host._ready(deep))
        finally:
            sys.setrecursionlimit(old_limit)
        self.assertEqual((got, fds()), (1, baseline))
        real_open = os.open
        for exc in (RecursionError("deep"), OSError(errno.EMFILE, "too many")):
            def opener(path, *args, _e=exc, **kw):
                if path == "d4":
                    raise _e
                return real_open(path, *args, **kw)
            with patch.object(host.os, "open", side_effect=opener):
                self.assertEqual((len(host._ready(deep)), fds()), (0, baseline))
        with patch.object(host, "proc_stat", side_effect=RuntimeError("boom")), \
                self.assertRaises(RuntimeError):
            host._ready(deep)
        self.assertEqual(fds(), baseline)


if __name__ == "__main__":
    unittest.main(verbosity=2)
