"""Daily collection packs every Git store ak knows, however busy its project is.

Offline: throwaway repositories under HOME, a live child in a checkout, and an injected clock.
"""

from contextlib import redirect_stdout
import fcntl
import io
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from fixtures.tick import only_passes
import test_no_background_git as nbg
from agentkit import config, gc, gitcall, orch, record, watch

DAY = 86400


class GitStoresPackedEveryDay(nbg.NoBackgroundGit):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "AK_HOST_READINGS": json.dumps({"disk_used_mb": 1, "disk_free_mb": 1000})}))
        self.stack.enter_context(patch.object(gc, "gc_candidates", return_value=iter(())))

    def pack_counts(self):
        pdir = self.repo / ".git/objects/pack"
        packs = {p.stem for p in pdir.glob("*.pack")} if pdir.is_dir() else set()
        cruft = {p.stem for p in pdir.glob("*.mtimes")} if pdir.is_dir() else set()
        return len(packs - cruft), len(cruft)

    def loose_count(self):
        return sum(1 for d in (self.repo / ".git/objects").iterdir()
                   if len(d.name) == 2 and d.is_dir() for f in d.iterdir() if f.is_file())

    def has_object(self, sha):
        return subprocess.run(["git", "-C", str(self.repo), "cat-file", "-e", sha],
                              capture_output=True).returncode == 0

    def collect(self, now, *, automatic=True):
        logs = []
        with patch.object(gc.time, "time", return_value=now):
            gc.gc(logs.append, automatic=automatic)
        return logs

    def age(self, sha, when):
        os.utime(self.repo / ".git/objects" / sha[:2] / sha[2:], (when, when))

    def test_busy_store_with_300_loose_objects_and_5_packs_is_packed_and_indexed(self):
        tree = self.worktree()
        tree_head = self.git(tree, "rev-parse", "HEAD")
        real_now = time.clock_gettime(time.CLOCK_REALTIME)
        old_t = real_now - 21 * DAY
        # Five packs plus an expired 3-week-old cruft pack.
        old_cruft = self.git(self.repo, "hash-object", "-w", "--stdin", input="expired cruft\n")
        self.age(old_cruft, old_t)
        self.git(self.repo, "repack", "-a", "-d", "-l", "--cruft", "-q")
        for i in range(4):
            (self.repo / f"p{i}.txt").write_text(f"pack {i}\n")
            self.git(self.repo, "add", f"p{i}.txt")
            self.git(self.repo, "commit", "-qm", f"pack {i}")
            self.git(self.repo, "repack", "-d", "-q")
        self.assertGreaterEqual(sum(self.pack_counts()), 5)
        # 300 reachable loose objects, staged change, hour-old dangling commit, 3-week-old loose.
        staging = self.root / "loose-src"
        staging.mkdir()
        files = [staging / f"f{i}.txt" for i in range(300)]
        for i, path in enumerate(files):
            path.write_text(f"loose-{i}\n")
        blobs = self.git(self.repo, "hash-object", "-w", "--stdin-paths",
                         input="\n".join(map(str, files)) + "\n").splitlines()
        big_tree = self.git(self.repo, "mktree", input="".join(
            f"100644 blob {sha}\tf{i}.txt\n" for i, sha in enumerate(blobs)))
        commit = self.git(self.repo, "commit-tree", big_tree, "-p",
                          self.git(self.repo, "rev-parse", "main"), "-m", "300 loose")
        self.git(self.repo, "update-ref", "refs/heads/main", commit)
        (tree / "staged.txt").write_text("in index\n")
        self.git(tree, "add", "staged.txt")
        hour_old = self.git(self.repo, "commit-tree", self.git(self.repo, "write-tree"), "-m", "h")
        self.age(hour_old, real_now - 3600)
        old_loose = self.git(self.repo, "hash-object", "-w", "--stdin", input="ancient loose\n")
        self.age(old_loose, old_t)
        self.assertGreaterEqual(self.loose_count(), 300)
        # Live process working inside the checkout, live run record and live seat.
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                  cwd=tree, stdin=subprocess.DEVNULL)
        self.addCleanup(lambda: (holder.terminate(), holder.wait(timeout=5)))
        (config.RUNS / "fix-api").mkdir()
        record.save_state(config.RUNS / "fix-api", {"repo": str(self.repo), "worktree": str(tree),
                                                    "state": "running", "pid": holder.pid})
        with patch.object(orch, "sessions", return_value=[{"name": "acme", "path": str(tree)}]):
            logs = self.collect(2 * DAY)
        self.assertIn(f"gc: packed {self.repo}", logs)
        ordinary, cruft = self.pack_counts()
        self.assertEqual((ordinary, self.loose_count()), (1, 0))
        self.assertLessEqual(cruft, 1)
        self.assertEqual(self.git(self.repo, "rev-parse", "main"), commit)
        self.assertEqual(self.git(tree, "rev-parse", "HEAD"), tree_head)
        self.assertEqual(self.git(tree, "show", ":staged.txt"), "in index")
        self.assertTrue(self.has_object(hour_old))
        self.assertFalse(self.has_object(old_loose))
        self.assertFalse(self.has_object(old_cruft))
        graph = self.repo / ".git/objects/info/commit-graph"
        self.assertTrue(graph.is_file() and b"BIDX" in graph.read_bytes())
        self.git(self.repo, "commit-graph", "verify")
        self.assertIn("pack 3", self.git(self.repo, "log", "--oneline", "--", "p3.txt"))
        self.git(self.repo, "fsck", "--full")
        self.assertEqual(self.global_config.read_bytes(), self.original)

    def test_commands_run_at_nice_19_single_threaded_and_after_state_lock_is_released(self):
        own = self.repository(self.root / "agentkit")
        from_run = self.repository(self.root / "outside-run")
        from_seat = self.repository(self.root / "outside-seat")
        unrelated = self.repository(self.root / "unrelated")
        (config.RUNS / "r1").mkdir()
        record.save_state(config.RUNS / "r1", {"repo": str(from_run), "state": "pass"})
        seen_cmds, real_popen = [], subprocess.Popen

        def spy(argv, **kw):
            if argv[:3] == ["nice", "-n", "19"]:
                seen_cmds.append(argv)
                self.assertEqual(kw["stdin"], subprocess.DEVNULL)
                with gc.retention.reading(config.STATE, directory=True) as fd:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return real_popen(argv, **kw)

        with patch.dict(os.environ, {"GIT_DIR": str(unrelated / ".git"),
                                     "GIT_WORK_TREE": str(unrelated)}), \
                patch.object(orch, "sessions",
                             return_value=[{"name": "s1", "path": str(from_seat)}]), \
                patch.object(subprocess, "Popen", side_effect=spy):
            self.collect(2 * DAY)
        commands = (("count-objects", "-v"), *gc.PACK_COMMANDS)
        for repo in (self.repo, own, from_run, from_seat):
            prefix = ["nice", "-n", "19", "git", "-C", str(repo),
                      "-c", "pack.threads=1", "-c", "pack.windowMemory=256m"]
            self.assertEqual([cmd for cmd in seen_cmds if str(repo) in cmd],
                             [[*prefix, *args] for args in commands])
        self.assertFalse((unrelated / ".git/objects/info/commit-graph").exists())

    def test_pack_and_loose_objects_must_fit_together_on_each_daily_pass(self):
        other = self.repository(config.CODE / "widgets")
        objects = self.repo / ".git/objects"
        (self.repo / "input").write_bytes(os.urandom(80 * 1024))
        self.git(self.repo, "add", "input")
        self.git(self.repo, "commit", "-qm", "bundle")
        self.git(self.repo, "repack", "-a", "-d", "-q")
        (self.repo / "input").write_bytes(os.urandom(80 * 1024))
        self.git(self.repo, "add", "input")

        def available(path):
            return (3.875, 4) if path == objects and low else (999, 1000)

        with patch.object(gc.host, "disk_use", available), \
                patch.object(subprocess, "Popen", wraps=subprocess.Popen) as started:
            low = True
            logs = self.collect(2 * DAY)
            commands = [args[0] for args, _ in started.call_args_list if str(self.repo) in args[0]]
            for command, *_ in gc.PACK_COMMANDS:
                self.assertFalse(any(command in argv for argv in commands), command)
            warning, = [line for line in logs if str(self.repo) in line]
            self.assertIn("128 KiB free", warning)
            self.assertIn(warning, (config.STATE / "gc.log").read_text())
            self.assertIn(f"gc: packed {other}", logs)
            self.assertEqual(self.git(self.repo, "config", "gc.auto"), "0")
            low = False
            logs = self.collect(3 * DAY)
            self.assertIn(f"gc: packed {self.repo}", logs)
            self.assertIn(f"gc: packed {other}", logs)
        self.assertEqual(self.loose_count(), 0)
        self.git(self.repo, "fsck", "--full")

    def test_tight_backing_volume_or_unknown_free_space_defers_packing(self):
        for readings, reason in (({"disk_used_mb": 1, "disk_free_mb": 1000,
                                   "virtiofs_free_mb": [100, 0]}, "0 KiB free"),
                                 ({}, "free space unknown")):
            with self.subTest(readings=readings), \
                    patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(readings)}):
                logs = []
                gc.pack_repositories(logs.append)
                warning, = logs
                self.assertIn(str(self.repo), warning)
                self.assertIn(reason, warning)
                self.assertGreater(self.loose_count(), 0)

    def test_unavailable_object_size_defers_packing(self):
        real = gitcall.run_capped

        def capped(argv, timeout, **kw):
            if "count-objects" in argv:
                self.assertEqual(timeout, 37)
                if code is None:
                    raise subprocess.TimeoutExpired(argv, timeout)
                return subprocess.CompletedProcess(argv, code, output)
            return real(argv, timeout, **kw)

        for code, output in ((None, b""), (1, b"size: 1\nsize-pack: 0\n"),
                             (0, b"size: 1\n"), (0, b"size: -1\nsize-pack: 0\n")):
            with self.subTest(code=code, output=output), \
                    patch.object(gitcall, "local_cap", return_value=37), \
                    patch.object(gitcall, "run_capped", capped):
                logs = []
                gc.pack_repositories(logs.append)
                warning, = logs
                self.assertIn(str(self.repo), warning)
                self.assertIn("count-objects", warning)
                self.assertGreater(self.loose_count(), 0)

    def test_graph_timeout_warns_and_writes_the_next_graph(self):
        other = self.repository(config.CODE / "widgets")
        stores = [(repo, repo / ".git") for repo in (self.repo, other)]
        writers, real = [], gitcall.run_capped

        def capped(argv, timeout, **kw):
            if argv[0] == "nice" and "commit-graph" in argv:
                self.assertEqual(argv[-4:],
                                 ["commit-graph", "write", "--reachable", "--changed-paths"])
                self.assertEqual(timeout, 37)
                writers.append(argv[argv.index("-C") + 1])
                if len(writers) == 1:
                    raise subprocess.TimeoutExpired(argv, timeout)
            return real(argv, timeout, **kw)

        logs = []
        with patch.object(gc, "known_repos", return_value=stores), \
                patch.object(gitcall, "local_cap", return_value=37), \
                patch.object(gitcall, "run_capped", side_effect=capped):
            gc.pack_repositories(logs.append)
        self.assertEqual(writers, [str(self.repo), str(other)])
        self.assertTrue(any("WARN" in line and str(self.repo) in line for line in logs), logs)
        self.assertIn(f"gc: packed {other}", logs)
        self.assertTrue((other / ".git/objects/info/commit-graph").is_file())
        self.git(other, "commit-graph", "verify")

    def test_failed_repo_loses_nothing_warns_and_packs_the_next(self):
        other = self.repository(config.CODE / "widgets")
        before = self.git(self.repo, "rev-parse", "HEAD")
        real_run = subprocess.run

        def fail_first(argv, **kw):
            return (subprocess.CompletedProcess(argv, 1)
                    if str(self.repo) in argv and "repack" in argv else real_run(argv, **kw))

        with patch.object(gc.subprocess, "run", side_effect=fail_first):
            logs = self.collect(2 * DAY)
        self.assertTrue(any("WARN" in line and str(self.repo) in line for line in logs), logs)
        self.assertIn("WARN", (config.STATE / "gc.log").read_text())
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), before)
        self.git(self.repo, "fsck", "--full")
        self.assertIn(f"gc: packed {other}", logs)
        self.assertTrue((other / ".git/objects/info/commit-graph").is_file())

    def test_hourly_disk_pressure_collection_still_packs_once_a_day_and_tick_packs_none(self):
        self.assertEqual(gc.HOUSEKEEPING_INTERVAL, 3600)
        with patch.object(gc, "pack_repositories", side_effect=AssertionError("manual packed")):
            self.collect(2 * DAY, automatic=False)
        self.assertNotIn("git housekeeping",
                         [name for name, _, _ in watch.local_passes({}, False, lambda _: None)])
        with only_passes(self.root, "collection"), patch.object(gc, "schedule_gc") as sched, \
                patch.object(gc, "pack_repositories", side_effect=AssertionError("tick packed")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(watch.main([]), 0)
        sched.assert_called_once()
        calls = []
        with patch.object(gc, "pack_repositories", side_effect=lambda _: calls.append("packed")):
            # If stamping gc.json fails (e.g. ENOSPC), packing does not run unstamped.
            with patch.object(config, "_write_json", side_effect=OSError(28, "No space left")):
                self.collect(2 * DAY)
            self.assertEqual(calls, [])
            with patch.object(gc, "disk_pressure", return_value=None):
                self.collect(2 * DAY)
            # Disk full from hour 1 to hour 23: collects hourly, never repacks early.
            with patch.object(gc, "disk_pressure", return_value=(90.0, 85.0)):
                for hour in range(1, 24):
                    self.collect(2 * DAY + hour * gc.HOUSEKEEPING_INTERVAL)
            self.assertEqual(len(calls), 1)
            stamp = json.loads((config.STATE / "gc.json").read_text())
            self.assertEqual((stamp["started_at"], stamp["packed_at"]),
                             (2 * DAY + 23 * gc.HOUSEKEEPING_INTERVAL, 2 * DAY))
            # Disk freed at hour 24: stores are still packed on the day, not delayed 23 hours.
            with patch.object(gc, "disk_pressure", return_value=None):
                self.collect(3 * DAY)
                self.collect(4 * DAY)
            self.assertEqual(len(calls), 3)

    def test_day_old_killed_lock_and_tmp_pack_are_cleared_while_fresh_ones_stay(self):
        now = time.clock_gettime(time.CLOCK_REALTIME)
        info = self.repo / ".git/objects/info"
        packs = self.repo / ".git/objects/pack"
        info.mkdir(exist_ok=True)
        packs.mkdir(exist_ok=True)
        lock = info / "commit-graph.lock"
        tmp = packs / ".tmp-99999999-pack-deadbeef.pack"
        lock.write_bytes(b"")
        tmp.write_bytes(b"partial")
        # Fresh (< 1 day old) leftovers from an active writer stay untouched.
        logs = self.collect(now)
        self.assertTrue(lock.exists() and tmp.exists())
        self.assertTrue(any("WARN" in line and "commit-graph" in line for line in logs), logs)
        # Once older than a day, collection clears both and writes the commit-graph cleanly.
        for path in (lock, tmp):
            os.utime(path, (now - 2 * DAY, now - 2 * DAY))
        logs = self.collect(now + DAY + 1)
        self.assertEqual([line for line in logs if "WARN" in line], [])
        self.assertFalse(lock.exists() or tmp.exists())
        self.assertTrue((info / "commit-graph").is_file())
        self.git(self.repo, "commit-graph", "verify")


def load_tests(_loader, _tests, _pattern):
    return unittest.TestSuite(GitStoresPackedEveryDay(n) for n in GitStoresPackedEveryDay.__dict__
                              if n.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
