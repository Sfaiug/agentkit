"""`ak run gc` sweeps every merged run's worktree, and the smoke suite leaves no sandbox behind.

Offline. Checkouts are tiny git repos under the test's own HOME, and nothing here touches
the real ~/.agentkit. Pids are either dead or this process; nothing signals anything.
"""

from contextlib import ExitStack, contextmanager, nullcontext, redirect_stdout
import errno
import fcntl
import gzip
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import SHM, Sandbox
from agentkit import (browser, config, file_blocks, gc, gitcall, land, orch, retention, run,
                      status, stop, transitions, worktrees)
from agentkit import record as run_record

DAY = 86400
DEAD = 99999999


class GcSweep(Sandbox):
    def setUp(self):
        # Sandbox pins menu.time.time at 10000, which is the time module. Ages of
        # more than a few hours would be negative, and retention ignores those.
        real_time = time.time
        super().setUp(directory=SHM)
        self.stack.enter_context(patch.object(time, "time", real_time))
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        # Every HEAD move git records here is two days old, as a checkout left alone has;
        # `aged` ages the rest.
        self.stack.enter_context(patch.dict(os.environ, {"AGENTKIT_GC_DISK_PERCENT": "100",
                                                         "GIT_COMMITTER_DATE": f"@{int(time.time() - 2 * DAY)}"}))
        # No process holds these checkouts: on a busy host git's detached auto maintenance, or a
        # harness scanning this one, is still in one as the collection looks, and it stays.
        self.stack.enter_context(patch.object(retention, "process_dirs", return_value=[]))
        # Each automatic sweep here is a scheduled pass, including retries.
        self.stack.enter_context(patch.object(gc, "gc_due", return_value=True))
        self.repo = self.make_repo("repo")
        self.other = self.make_repo("other")

    def make_repo(self, name):
        repo = self.root / name
        repo.mkdir()
        self.git(repo, "init", "-q", "-b", "main")
        self.git(repo, "config", "user.email", "s@localhost")
        self.git(repo, "config", "user.name", "sweep")
        (repo / "tracked").write_text("base\n")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-qm", "base")
        return repo

    def git(self, repo, *args):
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def listed(self, repo):
        return self.git(repo, "worktree", "list", "--porcelain")

    def branch_exists(self, repo, branch):
        proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet",
                               f"refs/heads/{branch}"], capture_output=True, text=True)
        return proc.returncode == 0

    def receipt(self, name, repo, state="pass", merged=True, dirty=False, **extra):
        """A merged run's record and checkout; `dirty` leaves the untracked output a
        real merged worktree tends to hold, which the collector's proof refuses."""
        directory, wt, branch = config.RUNS / name, config.WT / name, "ak/" + name
        directory.mkdir(parents=True)
        self.git(repo, "worktree", "add", "-q", str(wt), "-b", branch)
        if dirty:
            (wt / "stray.txt").write_text("left behind\n")
            (wt / "build").mkdir()
            (wt / "build" / "out.o").write_bytes(b"\0" * 4096)
        now = time.time()
        record = {"run_id": name, "title": name, "state": state, "verdict": "PASS",
                  "repo": str(repo), "worktree": str(wt), "branch": branch, "base": "main",
                  "delivery_sha": self.git(repo, "rev-parse", "HEAD"), "merged": merged,
                  "launched_session": None, "started_at": now - 90, "finished_at": now - 60,
                  "pid": DEAD, "process_identity": None, "reported": True, "rounds": 1, **extra}
        run_record.save_state(directory, record)
        (directory / "result.md").write_text("result\n")
        (directory / "task.md").write_text("task\n")
        (directory / "log.txt").write_text("log\n")
        return directory, wt, branch

    def sandbox(self, name, finished=True, live=False, age=60):
        """A smoke sandbox with its receipt: signed off or not, its writer dead or this
        process, and every timestamp `age` seconds back."""
        path = config.TMP / name
        path.mkdir()
        (path / "fixture").write_text("temp\n")
        self.assertTrue(retention.begin(path, "smoke"))
        record = retention.read_json(retention.marker(path))
        record["created_at"] = time.time() - age
        if finished:
            record["finished_at"] = time.time() - age
        record.update(run_record.process_owner() if live else {"pid": DEAD, "process_identity": None})
        retention.marker(path).write_text(json.dumps(record))
        now = time.time()
        for item in (path, path / "fixture", retention.marker(path)):
            os.utime(item, (now - age, now - age))
        return path

    def gc(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(gc.cmd_gc(list(argv)), 0)
        return out.getvalue()

    def test_automatic_preview_skips_the_manual_sweep(self):
        _, dirty, _ = self.receipt("dirty", self.repo, dirty=True)
        self.assertIn(f"gc: would remove merged-worktree {dirty}", self.gc("--dry-run"))
        with patch.object(gc, "sweep_plan", side_effect=AssertionError("manual sweep")):
            self.assertEqual(self.gc("--automatic", "--dry-run"), "gc: no eligible artifacts\n")
            _, clean, _ = self.receipt("clean", self.other)
            preview = self.gc("--dry-run", "--automatic")
            self.assertEqual(self.gc("--automatic", "--dry-run"), preview)
        self.assertIn(f"gc: would remove merged-worktree {clean}", preview)
        self.assertNotIn(str(dirty), preview)
        self.assertTrue(clean.is_dir())
        self.assertEqual((dirty / "stray.txt").read_text(), "left behind\n")

    @patch.dict(os.environ, {"LC_ALL": "C.UTF-8"})
    def test_automatic_preview_counts_unrecorded_worktrees_during_selection(self):
        old = self.aged(self.seat(self.repo, "old"), 2 * DAY)
        recent = self.seat(self.repo, "recent")
        detached = config.WT / "detached"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(detached))
        self.aged(detached, 2 * DAY)
        draft = self.seat(self.repo, "draft")
        (draft / "work").write_text("keep")
        self.aged(draft, 2 * DAY)
        unknown = config.WT / "unknown"
        unknown.mkdir()
        (unknown / "file").write_text("unique")
        self.receipt("recorded", self.other, dirty=True)

        with patch.object(gc, "holds_work", wraps=gc.holds_work) as proof:
            preview = self.gc("--dry-run", "--automatic")
            self.assertEqual(proof.call_count, 3)
        self.assertEqual(preview, self.gc("--automatic", "--dry-run"))
        removal, *details, kept, estimate = preview.splitlines()
        self.assertEqual(removal, f"gc: would remove orphan-worktree {old}: no run record")
        self.assertCountEqual(details, [
            f"gc: would keep worktree {recent}: no run record, recent",
            f"gc: would keep worktree {detached}: no run record, may hold work",
            f"gc: would keep worktree {draft}: no run record, may hold work",
            f"gc: would keep worktree {unknown}: no run record, unrecognized"])
        self.assertEqual(kept, "gc: worktrees kept without a run record · 1 recent · "
                               "2 may hold work · 1 unrecognized")
        self.assertIn("estimate of", estimate)
        self.assertNotIn("gc: worktrees kept", self.gc("--dry-run"))

    def test_automatic_preview_counts_recent_empty_folder_when_nothing_goes(self):
        for name in ("empty", "busy", "writing", "refused"):
            (config.WT / name).mkdir()
        (config.WT / "link").symlink_to(config.WT / "empty")
        (config.RUNS / "writing").mkdir()
        (config.RUNS / "writing" / "run.tmp").touch()
        config._write_json(config.STATE / "gc-leftovers.json", {str(config.WT / "refused"): time.time()})
        with (patch.object(retention, "process_paths", return_value={str(config.WT / "busy")}),
              patch.object(gc, "last_used", side_effect=AssertionError("Git on an empty folder")),
              io.TextIOWrapper(io.BytesIO(), "ascii") as out, redirect_stdout(out)):
            self.assertEqual(gc.cmd_gc(["--automatic", "--dry-run"]), 0)
            out.seek(0)
            self.assertEqual(out.read().splitlines(), [
                f"gc: would keep worktree {config.WT / 'empty'}: no run record, recent",
                "gc: worktrees kept without a run record, 1 recent",
                "gc: no eligible artifacts"])

    def test_automatic_preview_does_not_count_a_selected_checkout_if_its_record_vanishes(self):
        directory, wt, _ = self.receipt("merged", self.repo)
        children = retention.children

        def lose_record(path, **kw):
            if path == config.WT:
                (directory / "run.json").unlink()
            return children(path, **kw)

        with patch.object(retention, "children", lose_record):
            removal, estimate = self.gc("--automatic", "--dry-run").splitlines()
        self.assertEqual(removal, f"gc: would remove merged-worktree {wt}")
        self.assertIn("estimate of", estimate)

    def test_automatic_compression_skips_logs_using_at_most_one_fragment(self):
        directory, _, _ = self.receipt("archived", self.repo)
        root = directory / "round-1" / "reviewer"
        root.mkdir(parents=True)
        unit = os.statvfs(root).f_frsize
        empty, sparse, large = root / "stderr.log", root / "stdout.log", root / "events.jsonl"
        empty.touch()
        with sparse.open("wb") as stream:
            stream.seek(8 * unit)
            stream.write(b"x")
        self.assertLessEqual(sparse.stat().st_blocks * 512, unit)
        data = b"acme\n" * unit
        large.write_bytes(data)
        kept = {directory / "log.txt": b"log\n", empty: b"", sparse: bytes(8 * unit) + b"x"}

        def logs(automatic):
            return {Path(i["path"]): i["identity"] for i in gc.gc_plan(automatic=automatic)
                    if i["kind"] == "merged-log"}

        self.assertEqual(set(logs(False)), {*kept, large})
        self.assertEqual(logs(True), {large: retention.fingerprint(large)})
        gc.gc(lambda _: None, automatic=True)
        for path, content in kept.items():
            self.assertEqual(path.read_bytes(), content)
            self.assertFalse(path.with_name(path.name + ".gz").exists())
        self.assertFalse(large.exists())
        self.assertEqual(gzip.decompress((root / "events.jsonl.gz").read_bytes()), data)

    def test_automatic_compression_finishes_interrupted_small_logs(self):
        damaged, _, _ = self.receipt("damaged", self.repo)
        source, broken = damaged / "log.txt", damaged / "log.txt.gz"
        packed = bytearray(gzip.compress(source.read_bytes(), mtime=0))
        packed[10] |= 6  # Reserved DEFLATE block type after the gzip header.
        broken.write_bytes(packed)
        directory, _, _ = self.receipt("interrupted", self.repo)
        log, archive = directory / "log.txt", directory / "log.txt.gz"
        archive.write_bytes(gzip.compress(log.read_bytes()))
        root = directory / "round-1" / "executor"
        root.mkdir(parents=True)
        empty, part = root / "stderr.log", root / "stderr.log.gz.part"
        empty.touch()
        part.write_bytes(b"interrupted")
        other, mismatch = root / "stdout.log", root / "stdout.log.gz"
        other.write_bytes(b"new")
        mismatch.write_bytes(gzip.compress(b"old"))
        plan = gc.gc_plan(automatic=True)
        self.assertEqual({Path(i["path"]) for i in plan if i["kind"] == "merged-log"}, {log, empty})
        gc.gc(lambda _: None, automatic=True)
        self.assertFalse(log.exists() or empty.exists() or part.exists())
        self.assertEqual(gzip.decompress(archive.read_bytes()), b"log\n")
        self.assertEqual(gzip.decompress((root / "stderr.log.gz").read_bytes()), b"")
        self.assertEqual(other.read_bytes(), b"new")
        self.assertEqual(gzip.decompress(mismatch.read_bytes()), b"old")
        self.assertEqual(source.read_bytes(), b"log\n")
        self.assertEqual(broken.read_bytes(), packed)

    def test_automatic_compression_retries_only_matching_gzip_partials(self):
        directory, _, _ = self.receipt("retry", self.repo)
        prefix = b"run output\n" * 100000
        data = prefix + b"saved event\n"
        older = gzip.compress(prefix)
        same = older + gzip.compress(b"saved event\n")
        different = older + gzip.compress(b"other event\n")
        damaged = bytearray(gzip.compress(b"only copy\n"))
        damaged[-8] ^= 1  # A bad CRC can hide a mismatch before the decoder returns any bytes.
        cases = []
        for index, (packed, retry) in enumerate((
                (b"", True), (same, True), (older[:len(older) // 2], True), (same[:-4], True),
                (older, False), (same + gzip.compress(b"more"), False),
                (different, False), (different[:-4], False), (bytes(damaged), False))):
            root = directory / f"round-{index + 1}"
            root.mkdir()
            log, part, dest = (root / ("donewhen.log" + suffix) for suffix in ("", ".gz.part", ".gz"))
            log.write_bytes(data)
            part.write_bytes(packed)
            cases.append((log, part, dest, packed, retry))

        with patch.object(gc, "pack_repositories"):
            for _ in range(2):
                gc.gc(lambda _: None, automatic=True)
                for log, part, dest, packed, retry in cases:
                    with self.subTest(log=log):
                        if retry:
                            self.assertFalse(log.exists() or part.exists())
                            self.assertEqual(gzip.decompress(dest.read_bytes()), data)
                        else:
                            self.assertFalse(dest.exists())
                            self.assertEqual((log.read_bytes(), part.read_bytes()), (data, packed))

    def test_fragment_lookup_failure_keeps_nonempty_logs_eligible_once_per_device(self):
        logs = {self.receipt(name, self.repo)[0] / "log.txt" for name in ("first", "second")}
        with patch.dict(os.environ, {"AK_HOST_READINGS": "{}"}), \
                patch.object(os, "statvfs", side_effect=OSError) as lookup:
            plan = gc.gc_plan(automatic=True)
        lookup.assert_called_once()
        self.assertEqual({Path(i["path"]) for i in plan if i["kind"] == "merged-log"}, logs)

    def estimate(self, *paths, extra=()):
        plan = [dict(kind="old-run", action="remove", path=str(path)) for path in paths]
        with patch.object(gc, "gc_plan", return_value=[*plan, *extra]):
            return self.gc("--automatic", "--dry-run").splitlines()[-1]

    def test_automatic_estimate_walks_overlapping_removals_once_without_touching_them(self):
        tree = self.root / "tree"
        depth = 510  # Two recursive calls per level used to lose the whole subtotal.
        sub = tree.joinpath(*(["d"] * depth))
        sub.mkdir(parents=True)
        sparse, direct = sub / "sparse", self.root / "direct"
        with sparse.open("wb") as stream:
            stream.seek(32 * 1024 * 1024)
            stream.write(b"x")
        direct.write_bytes(b"d" * 8192)
        (tree / "link").symlink_to(self.repo)
        os.mkfifo(tree / "pipe")
        watched = (tree, sub, sparse, direct, tree / "link")
        for path in watched:
            os.utime(path, (1000, 1000), follow_symlinks=False)
        size = (sparse.stat().st_blocks + direct.stat().st_blocks) * 512
        with patch.object(os, "scandir", wraps=os.scandir) as scan:
            line = self.estimate(sparse, sub, tree, tree, direct, direct)
        self.assertIn(f"estimate of {size} bytes of file data", line)
        self.assertNotIn("incomplete", line)
        self.assertEqual(scan.call_count, depth + 1)
        for path in watched:
            self.assertEqual(path.lstat().st_atime_ns, 1000 * 10**9)

    def test_zero_estimate_excludes_outside_links_and_non_file_actions(self):
        one, two = self.root / "one", self.root / "two"
        one.write_bytes(b"x" * 8192)
        os.link(one, two)
        size = one.stat().st_blocks * 512
        self.assertIn(f"estimate of {size} bytes of file data", self.estimate(one, two))
        path = str(self.repo / "tracked")
        line = self.estimate(one, one, extra=[
            dict(kind="merged-log", action="compress", path=path),
            dict(kind="gone-job", action="stop", path=path),
            dict(kind="conversation", action="remove", path=path, id=path),
            dict(kind="remote-branch", action="remove", path=path)])
        self.assertIn("incomplete estimate of 0 bytes of file data", line)
        self.assertIn("disk may gain less", line)
        self.assertIn("compressions excluded", line.lower())

    def test_automatic_estimate_counts_all_names_across_overlapping_removals_once(self):
        a, b = self.root / "a", self.root / "b"
        a.mkdir()
        b.mkdir()
        data = a / "café"
        data.write_bytes(b"x" * 16384)
        size = data.stat().st_blocks * 512
        self.assertGreater(size, 0)
        alias = a / os.fsencode(data.name).decode("ascii", "surrogateescape")
        line = self.estimate(a, alias)
        self.assertIn(f"estimate of {size} bytes of file data", line)
        self.assertNotIn("incomplete", line)
        os.link(data, b / data.name)
        for path in (a, b, data):
            os.utime(path, (1000, 1000))
        self.assertIn("incomplete estimate of 0 bytes of file data", self.estimate(a, data, a))
        self.assertIn("incomplete estimate of 0 bytes of file data", self.estimate(a, alias))
        with patch.object(os, "scandir", wraps=os.scandir) as scan:
            line = self.estimate(a, b, a, data)
        self.assertEqual(scan.call_count, 2)
        self.assertIn(f"estimate of {size} bytes of file data", line)
        self.assertNotIn("incomplete", line)
        for path in (a, b, data):
            self.assertEqual(path.stat().st_atime_ns, 1000 * 10**9)
        os.link(data, self.root / "outside")
        self.assertIn("incomplete estimate of 0 bytes of file data", self.estimate(a, b, a, data))

    def test_a_moving_link_cannot_stand_in_for_an_outside_name(self):
        a, b = self.root / "a", self.root / "b"
        a.mkdir()
        b.mkdir()
        kept, good = self.root / "outside", self.root / "good"
        kept.write_bytes(b"k" * 16384)
        os.link(kept, a / "data")
        good.write_bytes(b"g" * 8192)
        size = good.stat().st_blocks * 512
        scan = os.scandir

        def moving(fd):
            for dest, src in ((b, a), (a, b)):
                if os.path.samestat(os.fstat(fd), dest.stat()) and (src / "data").exists():
                    (src / "data").rename(dest / "data")
            return scan(fd)

        with patch.object(os, "scandir", moving):
            line = self.estimate(a, b, good)
        self.assertIn(f"incomplete estimate of {size} bytes of file data", line)
        self.assertEqual(kept.stat().st_nlink, 2)

    def test_moving_a_verified_parent_only_loses_its_shared_file(self):
        a, b = self.root / "a", self.root / "b"
        a.mkdir()
        b.mkdir()
        (a / "first").write_bytes(b"x" * 16384)
        os.link(a / "first", b / "second")
        good = b / "good"
        good.write_bytes(b"g" * 8192)
        os.link(good, b / "other")
        size = good.stat().st_blocks * 512
        opening = os.open
        seen = False

        def move(name, flags, **kwargs):
            nonlocal seen
            if name == "second":
                if seen:
                    a.rename(self.root / "kept")
                seen = True
            return opening(name, flags, **kwargs)

        with patch.object(os, "open", move):
            line = self.estimate(a, b)
        self.assertIn(f"incomplete estimate of {size} bytes of file data", line)

    def test_automatic_estimate_keeps_verified_data_on_read_and_mount_failures(self):
        tree = self.root / "tree"
        bad = tree / "bad"
        bad.mkdir(parents=True)
        good = tree / "good"
        good.write_bytes(b"g" * 16384)
        unsafe = tree / "unsafe"
        unsafe.symlink_to(tree)
        os.utime(unsafe, (1000, 1000), follow_symlinks=False)
        size = good.stat().st_blocks * 512
        self.assertGreater(size, 0)
        expected = f"incomplete estimate of {size} bytes of file data"
        for lost in (tree / "missing", unsafe / "good"):
            self.assertIn(expected, self.estimate(good, lost))
            self.assertIn(expected, self.estimate(tree, lost))
        self.assertEqual(unsafe.lstat().st_atime, 1000)
        (bad / "other").write_bytes(b"x" * 8192)
        scan, mount = os.scandir, retention.mount_id

        @contextmanager
        def faulty_listing(fd):
            if os.path.samestat(os.fstat(fd), bad.stat()):
                raise PermissionError
            with scan(fd) as entries, patch.object(os.DirEntry, "is_dir", side_effect=OSError), \
                    patch.object(os, "open", wraps=os.open) as opened:
                yield entries
                # Unknown types must be inspected before the listing closes.
                self.assertIn(good.name, [call.args[0] for call in opened.call_args_list])

        with patch.object(os, "scandir", faulty_listing):
            self.assertIn(expected, self.estimate(tree))
            size = (bad / "other").stat().st_blocks * 512
            self.assertIn(f"incomplete estimate of {size} bytes of file data",
                          self.estimate(bad, bad / "other"))

        def bound(fd):
            return -1 if os.path.samestat(os.fstat(fd), entry.stat()) else mount(fd)

        for entry in (bad, bad / "other"):
            with patch.object(retention, "mount_id", bound):
                self.assertIn(expected, self.estimate(tree))
        with patch.object(retention, "mount_id", return_value=None):
            self.assertIn("incomplete estimate of 0 bytes of file data", self.estimate(tree))

    def test_swapping_a_parent_for_a_symlink_cannot_redirect_a_directory_read(self):
        parent = self.root / "parent"
        tree = parent / self.other.name
        tree.mkdir(parents=True)
        (tree / "data").write_bytes(b"x" * 8192)
        opening = os.open

        def swap(name, flags, **kwargs):
            if name == tree.name:
                parent.rename(self.root / "saved")
                parent.symlink_to(self.root)
                os.utime(parent, (1000, 1000), follow_symlinks=False)
            return opening(name, flags, **kwargs)

        with patch.object(os, "open", swap):
            self.assertIn("incomplete estimate of 0 bytes of file data", self.estimate(tree))
        self.assertEqual(parent.lstat().st_atime, 1000)

    def test_a_file_moving_between_planned_directories_cannot_count_twice(self):
        tracked = self.repo / "tracked"
        stable = sum(p.stat().st_blocks * 512 for tree in (self.repo, self.other)
                     for p in tree.rglob("*") if p.is_file() and p != tracked)
        scan = os.scandir

        def moving(fd):
            if os.path.samestat(os.fstat(fd), self.other.stat()):
                tracked.rename(self.other / "data")
            return scan(fd)

        with patch.object(os, "scandir", moving):
            line = self.estimate(self.repo, self.other)
        self.assertIn(f"incomplete estimate of {stable} bytes of file data", line)

    def test_a_single_link_file_that_gains_links_drops_only_its_own_blocks(self):
        a, b, c = self.root / "first", self.root / "second", self.root / "third"
        for folder in (a, b, c):
            folder.mkdir()
        archive, good = a / "archive", a / "good"
        archive.write_bytes(b"x" * 16384)
        good.write_bytes(b"g" * 8192)
        size = good.stat().st_blocks * 512
        scan = os.scandir

        def publish(fd):
            if os.path.samestat(os.fstat(fd), b.stat()):
                os.link(archive, self.root / "kept")
                os.link(archive, b / "copy")
                os.link(archive, c / "copy")
            return scan(fd)

        with patch.object(os, "scandir", publish):
            line = self.estimate(a, b, c)
        self.assertEqual(archive.stat().st_nlink, 4)
        self.assertIn(f"incomplete estimate of {size} bytes of file data", line)

    def test_invalid_gc_flags_are_refused_before_planning(self):
        with patch.object(gc, "sweep_plan", side_effect=AssertionError("manual sweep")), \
                patch.object(gc, "gc_plan", side_effect=AssertionError("collection plan")):
            for args in (["--automatic"], ["--dry-run", "--dry-run"],
                         ["--dry-run", "--automatic", "--automatic"],
                         ["--automatic", "--dry-run", "--bogus"]):
                with self.subTest(args=args), self.assertRaises(config.Error):
                    gc.cmd_gc(args)

    def test_a_string_merge_flag_cannot_authorize_merged_cleanup(self):
        directory, wt, branch = self.receipt("topic", self.repo)
        log = directory / "log.txt"
        log.write_bytes(b"events\n" * os.statvfs(log).f_frsize)
        plan = gc.gc_plan(automatic=True)
        self.assertTrue({str(wt), str(log)} <= {item["path"] for item in plan})

        run_record.save_state(directory, {**run_record.read_state(directory), "merged": "false"})
        for args in (["--dry-run"], ["--dry-run", "--automatic"]):
            preview = self.gc(*args)
            self.assertNotIn(str(wt), preview)
            self.assertNotIn(str(log), preview)
        with patch.object(gc, "gc_candidates", return_value=iter(plan)):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertTrue(wt.is_dir() and log.is_file() and self.branch_exists(self.repo, branch))

    def test_unconfirmed_merge_flags_keep_worktree_and_branch_on_settle(self):
        for name, overrides in (
                ("string-false", {"state": "pass", "merged": "false"}),
                ("int-one", {"state": "pass", "merged": 1}),
                ("string-handed-back", {"state": "pass", "merged": "false", "handed_back": True}),
                ("fail-merged", {"state": "fail", "merged": True}),
                ("stopped-merged", {"state": "stopped", "merged": True})):
            with self.subTest(case=name):
                directory, wt, branch = self.receipt(name, self.repo, **overrides)
                state = run_record.read_state(directory)
                self.assertIs(worktrees._branch_stays(state, state, directory), True)
                worktrees.settle_run(state, directory)
                self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch))
                if overrides["state"] == "pass":
                    worktrees._drop_told(state, lambda _: None, directory)
                    self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch))

        directory, wt, branch = self.receipt("fail-handed-back", self.repo, state="fail",
                                             merged=True, handed_back=True)
        (wt / "draft.txt").write_text("keep me\n")
        state = run_record.read_state(directory)
        with run_record.recovery_lock(directory):
            worktrees._drop_told(state, lambda _: None, directory)
            self.assertTrue(wt.is_dir())
        self.assertFalse(wt.exists())
        self.assertTrue(self.branch_exists(self.repo, branch))
        self.assertEqual(self.git(self.repo, "show", f"{branch}:draft.txt"), "keep me")
        self.assertFalse(worktrees._same_ending({**state, "state": "pass", "merged": True},
                                                {**state, "state": "pass", "merged": 1}))

        for name, flag in (("not-needed-false", False), ("not-needed-string-false", "false")):
            with self.subTest(case=name):
                directory, wt, branch = self.receipt(name, self.repo, state="not_needed",
                                                     verdict=None, not_needed="already fixed",
                                                     merged=flag)
                tracked = wt / "tracked"
                tracked.write_text("staged change\n")
                self.git(wt, "add", "tracked")
                tracked.write_text("later edit\n")
                logs = []
                worktrees.settle_run(run_record.read_state(directory), directory, logs.append)
                self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch))
                self.assertEqual(self.git(wt, "show", ":tracked"), "staged change")
                self.assertEqual(tracked.read_text(), "later edit\n")
                self.assertTrue(any("staged work" in line for line in logs), logs)

    def test_settle_keeps_project_cleanup_output_through_repeated_automatic_attempts(self):
        runs = self.root / "cleanup-runs"
        self._declare_cleanup(f'echo "$PWD" >> "{runs}"; printf recovered > export.txt')
        head = self.git(self.repo, "rev-parse", "HEAD")
        for name, state, merged, extra in (
                ("merged-pass", "pass", True, {}),
                ("not-needed", "not_needed", False, {"verdict": None, "not_needed": "done"}),
                ("not-needed-base", "not_needed", False,
                 {"verdict": None, "not_needed": "done", "delivery_sha": None, "base_sha": head})):
            with self.subTest(case=name):
                runs.unlink(missing_ok=True)
                directory, wt, branch = self.receipt(name, self.repo, state=state, merged=merged, **extra)
                logs = []
                for _ in range(2):
                    worktrees.settle_run(run_record.read_state(directory), directory, logs.append)
                with run_record.recovery_lock(directory):
                    worktrees.settle_run(run_record.read_state(directory), directory, logs.append)
                gc.gc(lambda _: None, automatic=True)
                self.assertTrue((directory / "cleanup.log").is_file() and wt.is_dir() and self.branch_exists(self.repo, branch))
                self.assertTrue(any(f"WARN left worktree {wt}:" in line for line in logs), logs)
                self.assertEqual((runs.read_text().splitlines(), (wt / "export.txt").read_text()), ([str(wt)], "recovered"))
                if merged:
                    self.gc()
                    self.assertFalse(wt.exists() or self.branch_exists(self.repo, branch))
                else:
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(stop.cmd_clean([name]), 0)
                    self.assertFalse(wt.exists())
                    self.assertEqual((self.git(self.repo, "show", f"{branch}:export.txt"), runs.read_text().splitlines()),
                                     ("recovered", [str(wt)]))

    def test_settle_distinguishes_cleanup_work_from_clean_and_disposable_completions(self):
        runs, sub = self.root / "clean-runs", ("-c", "protocol.file.allow=always", "submodule")
        (self.other / ".gitignore").write_text("*.log\n")
        self.git(self.other, "add", ".")
        self.git(self.other, "commit", "-qm", "ignore logs")
        (self.repo / ".gitignore").write_text("out/\nignored/\ndata/\n.pytest_cache/\n")
        for rel, body in (("src/a.py", "a = 1\n"), ("dist/app.js", "built")):
            (self.repo / rel).parent.mkdir(exist_ok=True)
            (self.repo / rel).write_text(body)
        self.git(self.repo, "add", ".gitignore", "src", "dist")
        self.git(self.repo, *sub, "add", "-q", str(self.other), "config")
        self.git(self.repo, "commit", "-qm", "fixtures")
        sub_commit = ('cd config && git checkout -q -b saved && printf saved > export.txt && git add export.txt '
                      '&& git -c user.name=a -c user.email=a@localhost commit -qm saved && git checkout -q --detach HEAD~1')
        for name, state, merged, cmd, leaf, expected, extra in (
                ("modified", "pass", True, "printf changed > tracked", "tracked", "changed", {}),
                ("ignored", "not_needed", False, "mkdir -p out; printf dump > out/export.sql", "out/export.sql", "dump", {}),
                ("artifact", "pass", True, "printf recovered > report.txt", "report.txt", "recovered", {"artifacts": ["report.txt"]}),
                ("sub-ignored", "pass", True, "printf sub > config/export.log", "config/export.log", "sub", {}),
                ("sub-commit", "pass", True, sub_commit, "config/tracked", None, {}),
                ("nested-repo", "not_needed", False, "cd src && git init -q -b main", "src/.git/HEAD", None, {}),
                ("committed", "pass", True, 'printf saved > export.txt && git add export.txt && git commit -qm saved',
                 "export.txt", "saved", {})):
            with self.subTest(kept=name):
                self._declare_cleanup(cmd)
                directory, wt, branch = self.receipt(name, self.repo, state=state, merged=merged, **extra)
                if name.startswith("sub-"):
                    self.git(wt, *sub, "update", "-q", "--init")
                for _ in range(2):
                    worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
                self.assertTrue((directory / "cleanup.log").is_file() and wt.is_dir() and self.branch_exists(self.repo, branch))
                if expected is not None:
                    self.assertEqual((wt / leaf).read_text(), expected)
                elif name == "sub-commit":
                    self.assertEqual(self.git(wt / "config", "show", "saved:export.txt"), "saved")
                else:
                    self.assertTrue((wt / leaf).is_file())
                if name == "committed":
                    self.assertEqual(self.git(self.repo, "show", f"{branch}:export.txt"), "saved")
        # Uncertainty defers; a clean retry then removes.
        self._declare_cleanup("true")
        directory, wt, branch = self.receipt("uncertain", self.repo, state="pass", merged=True)
        logs, diff = [], gitcall._diff_paths
        with patch.object(gitcall, "_diff_paths", lambda *a, **kw: (
                (_ for _ in ()).throw(config.Error("index unavailable")) if (directory / "cleanup.log").exists()
                else diff(*a, **kw))):
            worktrees.settle_run(run_record.read_state(directory), directory, logs.append)
        self.assertTrue((directory / "cleanup.log").is_file() and wt.is_dir() and self.branch_exists(self.repo, branch))
        self.assertTrue(any("index unavailable" in line for line in logs), logs)
        worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
        self.assertFalse(wt.exists() or self.branch_exists(self.repo, branch))
        # Pre-existing drafts, ignored files, deletions, and unverified submodule stores stay through retries.
        declared = None
        for name, state, merged, cmd, setup in (
                ("pre-draft", "pass", True, f'echo "$PWD" >> "{runs}"; true', "draft"),
                ("pre-ignored", "not_needed", False, f'echo "$PWD" >> "{runs}"; true', "ignored"),
                ("pre-submodule", "pass", True, f'echo "$PWD" >> "{runs}"; true', "submodule"),
                ("pre-sub-commit", "pass", True, f'echo "$PWD" >> "{runs}"; true', "sub-commit"),
                ("deinit-submodule", "pass", True, f'echo "$PWD" >> "{runs}"; git submodule deinit -f --all', "sub-commit"),
                ("deleted-committed", "pass", True, f'echo "$PWD" >> "{runs}"; rm -rf build dist', "build")):
            with self.subTest(preexisting=name):
                runs.unlink(missing_ok=True)
                if cmd != declared:
                    self._declare_cleanup(cmd)
                    declared = cmd
                extra = ({"verdict": None, "not_needed": "done", "delivery_sha": None,
                          "base_sha": self.git(self.repo, "rev-parse", "HEAD")}
                         if state == "not_needed" else {})
                directory, wt, branch = self.receipt(name, self.repo, state=state, merged=merged, **extra)
                if setup == "draft":
                    (wt / "notes").write_text("only copy")
                elif setup == "ignored":
                    (wt / "ignored").mkdir()
                    (wt / "ignored/out.o").write_text("only copy")
                elif setup == "build":
                    (wt / "build").mkdir()
                    (wt / "build/out.o").write_bytes(b"x")
                else:
                    self.git(wt, *sub, "update", "-q", "--init")
                    if setup == "sub-commit":
                        folder = wt / "config"
                        self.git(folder, "switch", "-qc", "private")
                        (folder / "draft").write_text("local only")
                        self.git(folder, "add", "draft")
                        self.git(folder, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
                                 "commit", "-qm", "new")
                        self.git(folder, "switch", "-q", "--detach", "HEAD~1")
                        self.assertEqual(self.git(wt, "status", "--porcelain"), "")
                for _ in range(2):
                    worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
                self.assertTrue((directory / "cleanup.log").is_file() and runs.read_text().splitlines() == [str(wt)])
                self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch))
                if setup == "draft":
                    self.assertEqual((wt / "notes").read_text(), "only copy")
                elif setup == "ignored":
                    self.assertEqual((wt / "ignored/out.o").read_text(), "only copy")
                elif setup == "sub-commit":
                    git_dir = self.repo / ".git/worktrees" / wt.name / "modules/config"
                    self.assertEqual(self.git(git_dir, "show", "private:draft"), "local only")
        # Clean controls, junk rewrites, unreadable dirs removed by cleanup, and removed generated files remove.
        junk_files = ((".pytest_cache/lastfailed", b"old"),)
        for name, state, merged, cmd, extra, files in (
                ("clean-pass", "pass", True, f'echo "$PWD" >> "{runs}"; rm -rf __pycache__ scratch.tmp', {},
                 (("__pycache__/mod.pyc", b"pyc"), ("scratch.tmp", b"temp\n"), ("other.pyc", b"pyc"))),
                ("clean-not-needed", "not_needed", False, f'echo "$PWD" >> "{runs}"; true',
                 {"verdict": None, "not_needed": "done", "delivery_sha": None}, ()),
                ("removed-ignored", "pass", True, f'echo "$PWD" >> "{runs}"; rm -rf ignored out', {},
                 (("ignored/out.o", b"built"), ("out/deps/app-1", b"built"))),
                ("private-data", "pass", True, f'echo "$PWD" >> "{runs}"; chmod -R u+rwx data && rm -rf data', {}, "private"),
                ("rewritten-junk", "pass", True, f'echo "$PWD" >> "{runs}"; printf new > .pytest_cache/lastfailed', {}, junk_files),
                ("restored-tracked", "pass", True, f'echo "$PWD" >> "{runs}"; printf tmp > tracked && git checkout -q -- tracked', {}, junk_files),
                ("chmod-worktree", "pass", True, f'echo "$PWD" >> "{runs}"; chmod -R u+w .', {}, junk_files),
                ("emptied-folder", "pass", True, f'echo "$PWD" >> "{runs}"; rm -f build/*', {}, (("build/out.o", b"x"),))):
            with self.subTest(clean=name):
                runs.unlink(missing_ok=True)
                if cmd != declared:
                    self._declare_cleanup(cmd)
                    declared = cmd
                self.git(self.repo, "gc", "-q")
                if state == "not_needed":
                    extra = {**extra, "base_sha": self.git(self.repo, "rev-parse", "HEAD")}
                directory, wt, branch = self.receipt(name, self.repo, state=state, merged=merged, **extra)
                if files == "private":
                    (wt / "data").mkdir()
                    (wt / "data" / "PG_VERSION").write_text("16")
                    (wt / "data").chmod(0)
                    self.addCleanup(lambda p=wt / "data": os.path.lexists(p) and p.chmod(0o700))
                else:
                    for rel, data in files:
                        (wt / rel).parent.mkdir(parents=True, exist_ok=True)
                        (wt / rel).write_bytes(data)
                worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
                self.assertTrue((directory / "cleanup.log").is_file() and runs.read_text().splitlines() == [str(wt)])
                self.assertFalse(wt.exists() or self.branch_exists(self.repo, branch))

    def test_settle_without_project_cleanup_keeps_local_work_and_removes_clean(self):
        sub = ("-c", "protocol.file.allow=always", "submodule")
        self.git(self.repo, *sub, "add", "-q", str(self.other), "config")
        self.git(self.repo, "commit", "-qm", "add submodule")
        (self.repo / ".git/info/exclude").write_text("notes.csv\n")
        head = self.git(self.repo, "rev-parse", "HEAD")
        redundant = {"state": "not_needed", "merged": False, "verdict": None,
                     "not_needed": "fixed", "delivery_sha": None, "base_sha": head}
        with patch.object(browser, "close_owned"):
            for kind in ("untracked", "ignored", "modified", "deleted", "staged", "staged-delete",
                         "commit", "detached", "switched", "assume-edit", "assume-del", "skip-edit",
                         "skip-del", "ita-assume", "sub-init", "sub-deinit", "junk-link", "index-lock"):
                extra = redundant if kind in ("ignored", "deleted", "staged-delete", "skip-edit", "sub-deinit") else {}
                with self.subTest(kept=kind):
                    directory, wt, branch = self.receipt(f"noclean-{kind}", self.repo, **extra)
                    admin = self.repo / ".git/worktrees" / wt.name
                    if kind == "untracked":
                        (wt / "draft.txt").write_text("draft\n")
                    elif kind == "ignored":
                        (wt / "notes.csv").write_text("private\n")
                    elif kind == "modified":
                        (wt / "tracked").write_text("edited\n")
                    elif kind == "deleted":
                        (wt / "tracked").unlink()
                    elif kind == "staged":
                        (wt / "tracked").write_text("staged\n")
                        self.git(wt, "add", "tracked")
                    elif kind == "staged-delete":
                        self.git(wt, "rm", "-q", "tracked")
                    elif kind == "commit":
                        (wt / "tracked").write_text("local\n")
                        self.git(wt, "add", "tracked")
                        self.git(wt, "commit", "-qm", "local only")
                    elif kind == "detached":
                        self.git(wt, "checkout", "-q", "--detach", "HEAD")
                    elif kind == "switched":
                        self.git(wt, "switch", "-qc", "ak/other-work")
                    elif kind in ("assume-edit", "assume-del", "skip-edit", "skip-del"):
                        flag = "--assume-unchanged" if kind.startswith("assume") else "--skip-worktree"
                        self.git(wt, "update-index", flag, "tracked")
                        if kind.endswith("-del"):
                            (wt / "tracked").unlink()
                        else:
                            (wt / "tracked").write_text("hidden\n")
                    elif kind == "ita-assume":
                        (wt / "empty.txt").write_bytes(b"")
                        self.git(wt, "add", "-N", "empty.txt")
                        self.git(wt, "update-index", "--assume-unchanged", "empty.txt")
                        (wt / "empty.txt").unlink()
                    elif kind in ("sub-init", "sub-deinit"):
                        self.git(wt, *sub, "update", "-q", "--init")
                        if kind == "sub-deinit":
                            self.git(wt, *sub, "deinit", "-f", "--all")
                    elif kind == "junk-link":
                        (wt / "node_modules").symlink_to(self.root)
                    elif kind == "index-lock":
                        (admin / "index.lock").touch()
                    tip_before = self.git(self.repo, "rev-parse", branch)
                    logs = []
                    for _ in range(2):
                        worktrees.settle_run(run_record.read_state(directory), directory, logs.append)
                    with run_record.recovery_lock(directory):
                        worktrees.settle_run(run_record.read_state(directory), directory, logs.append)
                    self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch), logs)
                    self.assertEqual(self.git(self.repo, "rev-parse", branch), tip_before)
                    self.assertTrue(any(f"WARN left worktree {wt}:" in line for line in logs), logs)
                    self.assertFalse((directory / "cleanup.log").exists())
            # Proof must not rewrite split-index files even when a tracked file's mtime changed.
            directory, wt, branch = self.receipt("split-kept", self.repo)
            self.git(wt, "update-index", "--split-index")
            self.git(wt, "config", "splitIndex.maxPercentChange", "0")
            self.git(wt, "config", "splitIndex.sharedIndexExpire", "now")
            (wt / "notes.csv").write_text("keep\n")
            os.utime(wt / "tracked", (1_000_000_005, 1_000_000_005))
            admin = self.repo / ".git/worktrees" / wt.name
            idx_before = {p.name: p.read_bytes() for p in admin.iterdir() if "index" in p.name}
            worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
            self.assertTrue(wt.is_dir())
            self.assertEqual({p.name: p.read_bytes() for p in admin.iterdir() if "index" in p.name}, idx_before)
            # Proof failure defers, then a clean retry removes; disposable caches & uninit submodules remove.
            for kind, extra in (("clean-merged", {}), ("clean-redundant", redundant),
                                ("caches", {}), ("clean-assume", {})):
                with self.subTest(clean=kind):
                    directory, wt, branch = self.receipt(f"noclean-{kind}", self.repo, **extra)
                    if kind == "caches":
                        for rel in ("__pycache__/mod.pyc", "other.pyc", ".pytest_cache/lastfailed",
                                    "node_modules/pkg/index.js"):
                            (wt / rel).parent.mkdir(parents=True, exist_ok=True)
                            (wt / rel).write_bytes(b"cache")
                    elif kind == "clean-assume":
                        self.git(wt, "update-index", "--assume-unchanged", "tracked")
                    if kind == "clean-merged":
                        logs = []
                        with patch.object(gitcall, "_diff_paths", side_effect=config.Error("index unreadable")):
                            worktrees.settle_run(run_record.read_state(directory), directory, logs.append)
                        self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch))
                        self.assertTrue(any("index unreadable" in line for line in logs), logs)
                    with run_record.recovery_lock(directory):
                        worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
                    self.assertFalse(wt.exists() or self.branch_exists(self.repo, branch))
            # Missing checkout, explicit stop, and failed-run saving keep their existing behaviour.
            directory, wt, branch = self.receipt("missing-noclean", self.repo)
            shutil.rmtree(wt)
            worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
            self.assertFalse(self.branch_exists(self.repo, branch))
            directory, wt, branch = self.receipt("stopped-noclean", self.repo, state="running", merged=False)
            (wt / "notes.csv").write_text("discard on explicit stop\n")
            with patch.object(stop, "_stop_processes"), patch.object(stop.transitions, "history_finish"):
                stop.end(directory, keep=False, why="stopped")
            self.assertFalse(wt.exists() or self.branch_exists(self.repo, branch))
            directory, wt, branch = self.receipt("failed-noclean", self.repo, state="fail",
                                                 merged=False, verdict="FAIL", handed_back=True)
            (wt / "draft.txt").write_text("saved\n")
            worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
            self.assertFalse(wt.exists())
            self.assertEqual(self.git(self.repo, "show", f"{branch}:draft.txt"), "saved")
            # Sparse repo: clean excluded paths settle; hidden edits/deletions still hold.
            sparse_repo = self.make_repo("sparse-repo")
            for rel, body in (("docs/guide", "guide\n"), ("src/app", "app\n")):
                (sparse_repo / rel).parent.mkdir(exist_ok=True)
                (sparse_repo / rel).write_text(body)
            self.git(sparse_repo, "add", ".")
            self.git(sparse_repo, "commit", "-qm", "folders")
            self.git(sparse_repo, "sparse-checkout", "set", "src")
            for case in ("clean", "included-del", "excluded-edit"):
                with self.subTest(sparse=case):
                    directory, wt, branch = self.receipt(f"sparse-{case}", sparse_repo)
                    if case == "included-del":
                        self.git(wt, "update-index", "--skip-worktree", "src/app")
                        (wt / "src/app").unlink()
                    elif case == "excluded-edit":
                        (wt / "docs").mkdir()
                        (wt / "docs/guide").write_text("edited\n")
                    worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
                    expect = case != "clean"
                    self.assertEqual((wt.is_dir(), self.branch_exists(sparse_repo, branch)), (expect, expect))
            # Projects that ran a cleanup command use the same settlement proof.
            for name, cmd in (("index-lock", "touch $(git rev-parse --git-path index.lock)"),
                              ("head-lock", "touch $(git rev-parse --git-path HEAD.lock)"),
                              ("ita-gone", "touch gen && git add -N gen && rm gen"),
                              ("cache-fifo", "mkdir -p node_modules && mkfifo node_modules/pipe")):
                with self.subTest(after_cleanup=name):
                    self._declare_cleanup(cmd)
                    directory, wt, branch = self.receipt(f"after-{name}", self.repo)
                    for _ in range(2):
                        worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
                    self.assertTrue((directory / "cleanup.log").is_file())
                    self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch))

    def test_settle_missing_checkout_keeps_unconfirmed_branch_and_reports_honestly(self):
        head = self.git(self.repo, "rev-parse", "HEAD")
        redundant = {"state": "not_needed", "merged": False, "verdict": None,
                     "not_needed": "fixed", "delivery_sha": None, "base_sha": head}
        with patch.object(browser, "close_owned"):
            for name, extra, remove_kind in (
                    ("merged-rm", {}, "worktree"),
                    ("redundant-rm", redundant, "worktree"),
                    ("merged-rmtree", {}, "rmtree"),
                    ("redundant-packed", redundant, "packed")):
                with self.subTest(case=name):
                    directory, wt, branch = self.receipt(name, self.repo, **extra)
                    (wt / "tracked").write_text(f"extra {name}\n")
                    self.git(wt, "commit", "-qam", "local only")
                    if remove_kind == "rmtree":
                        shutil.rmtree(wt)
                    else:
                        self.git(self.repo, "worktree", "remove", str(wt))
                    if remove_kind == "packed":
                        self.git(self.repo, "pack-refs", "--all", "--prune")
                    logs = []
                    for _ in range(2):
                        worktrees.settle_run(run_record.read_state(directory), directory, logs.append)
                    worktrees._drop_told(run_record.read_state(directory), logs.append, directory)
                    with run_record.recovery_lock(directory):
                        worktrees.settle_run(run_record.read_state(directory), directory, logs.append)
                    with run_record.recovery_lock(directory):
                        worktrees._drop_told(run_record.read_state(directory), logs.append, directory)
                    self.assertFalse((directory / "cleanup.log").exists())
                    self.assertFalse((self.repo / ".git/worktrees" / wt.name).exists())
                    self.assertTrue(self.branch_exists(self.repo, branch))
                    self.assertEqual(self.git(self.repo, "show", f"{branch}:tracked"), f"extra {name}")
                    self.assertTrue(any(f"WARN kept branch {branch}:" in line for line in logs), logs)
                    saved = run_record.read_state(directory)
                    self.assertFalse(run_record.branch_gone(saved))
                    self.assertEqual(status.workspace_location(saved, False), "removed; branch/PR retained")
                    self.assertEqual(transitions.change_on(branch, self.repo), directory.name)
                    # A clean retry once the branch matches its settled commit releases it and updates status.
                    self.git(self.repo, "branch", "-f", branch, head)
                    if remove_kind == "packed":
                        self.git(self.repo, "pack-refs", "--all", "--prune")
                    with run_record.recovery_lock(directory):
                        worktrees.settle_run(run_record.read_state(directory), directory, logs.append)
                    self.assertFalse(self.branch_exists(self.repo, branch))
                    settled = run_record.read_state(directory)
                    self.assertTrue(run_record.branch_gone(settled))
                    self.assertEqual(status.workspace_location(settled, False), "removed; branch removed")
                    self.assertIsNone(transitions.change_on(branch, self.repo))

            # Uncertainty fails closed and keeps reporting truthful: unresolvable expected commit,
            # branch moving during verification, and staged work in a leftover registration.
            directory, wt, branch = self.receipt(
                "missing-expected", self.repo, state="not_needed", merged=False, verdict=None,
                not_needed="fixed", delivery_sha=None, base_sha=None, base="missing-target")
            self.git(self.repo, "worktree", "remove", str(wt))
            worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
            self.assertTrue(self.branch_exists(self.repo, branch))
            self.assertFalse(run_record.branch_gone(run_record.read_state(directory)))

            directory, wt, branch = self.receipt("moving-tip", self.repo)
            self.git(self.repo, "worktree", "remove", str(wt))
            (self.repo / "tracked").write_text("late commit\n")
            self.git(self.repo, "add", "tracked")
            late = self.git(self.repo, "commit-tree", self.git(self.repo, "write-tree"),
                            "-p", head, "-m", "late")
            self.git(self.repo, "reset", "--hard", "-q", "HEAD")
            expected = worktrees._expected_commit

            def race(state, repo, env):
                result = expected(state, repo, env)
                self.git(self.repo, "update-ref", f"refs/heads/{branch}", late, head)
                return result

            with patch.object(worktrees, "_expected_commit", side_effect=race):
                worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
            self.assertEqual(self.git(self.repo, "rev-parse", branch), late)
            self.assertFalse(run_record.branch_gone(run_record.read_state(directory)))

            # Refusals before branch drop (staged registration or branch held by another checkout)
            # keep the branch and report it retained honestly.
            for name, extra, hold in (
                    ("merged-staged", {}, "staged"),
                    ("redundant-staged", redundant, "staged"),
                    ("merged-primary", {}, "primary"),
                    ("merged-other-wt", {}, "worktree")):
                with self.subTest(refused=name):
                    directory, wt, branch = self.receipt(name, self.repo, **extra)
                    (wt / "tracked").write_text(f"extra {name}\n")
                    self.git(wt, "commit", "-qam", "local only")
                    holder = self.root / f"holder-{name}"
                    if hold == "staged":
                        self.stage_only(wt)
                        shutil.rmtree(wt)
                    else:
                        self.git(self.repo, "worktree", "remove", str(wt))
                        if hold == "primary":
                            self.git(self.repo, "switch", "-q", branch)
                        else:
                            self.git(self.repo, "worktree", "add", "-q", str(holder), branch)
                    for _ in range(2):
                        worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
                    saved = run_record.read_state(directory)
                    self.assertTrue(self.branch_exists(self.repo, branch))
                    self.assertFalse(run_record.branch_gone(saved))
                    self.assertEqual(status.workspace_location(saved, False), "removed; branch/PR retained")
                    self.assertEqual(transitions.change_on(branch, self.repo), directory.name)
                    if hold == "staged":
                        admin = self.repo / ".git/worktrees" / wt.name
                        self.assertTrue((admin / "index").is_file())
                        self.assertEqual(self.git(self.repo, f"--git-dir={admin}", "show", ":tracked"),
                                         "only staged")
                    else:
                        if hold == "primary":
                            self.git(self.repo, "switch", "-q", "main")
                        else:
                            self.git(self.repo, "worktree", "remove", str(holder))
                        self.git(self.repo, "branch", "-f", branch, head)
                        worktrees.settle_run(run_record.read_state(directory), directory, lambda _: None)
                        self.assertFalse(self.branch_exists(self.repo, branch))
                        self.assertTrue(run_record.branch_gone(run_record.read_state(directory)))

            # Intentional stop still drops a missing checkout's advanced branch.
            directory, wt, branch = self.receipt("stopped-missing", self.repo, state="running", merged=False)
            (wt / "tracked").write_text("discard on stop\n")
            self.git(wt, "commit", "-qam", "local only")
            self.git(self.repo, "worktree", "remove", str(wt))
            with patch.object(stop, "_stop_processes"), patch.object(stop.transitions, "history_finish"):
                stop.end(directory, keep=False, why="stopped")
            self.assertFalse(self.branch_exists(self.repo, branch))

    def test_merged_worktree_in_a_second_repo_is_removed(self):
        self.stack.enter_context(patch.object(file_blocks, "estimate", side_effect=AssertionError))
        first, first_wt, first_branch = self.receipt("first", self.repo, dirty=True)
        second, second_wt, second_branch = self.receipt("second", self.other, dirty=True)
        unmerged, unmerged_wt, _ = self.receipt("unmerged", self.other, merged=False)
        running, running_wt, _ = self.receipt("running", self.other, state="running")
        # The collector's proof leaves a dirty tree; the sweep takes it, in either repo.
        self.assertNotIn(str(second_wt), {item["path"] for item in gc.gc_plan()})
        self.assertEqual({item["path"] for item in gc.sweep_plan()},
                         {str(first_wt), str(second_wt)})
        dry = self.gc("--dry-run")
        self.assertIn(f"gc: would remove merged-worktree {second_wt}", dry)
        self.assertTrue(second_wt.is_dir())
        out = self.gc()
        for wt in (first_wt, second_wt):
            self.assertFalse(wt.exists(), wt)
            self.assertIn(f"gc: remove merged-worktree {wt}", out)
        self.assertNotIn(str(second_wt), self.listed(self.other))
        self.assertFalse(self.branch_exists(self.other, second_branch))
        self.assertFalse(self.branch_exists(self.repo, first_branch))
        self.assertRegex(out, r"gc: removed 2 merged worktrees and 0 smoke sandboxes, "
                              r"[0-9.]+ [kMG]?B freed")
        for directory in (first, second):
            self.assertTrue((directory / "result.md").is_file())
            self.assertTrue((directory / "run.json").is_file())
        # A pass that did not merge, and a run still going, keep their trees.
        self.assertTrue(unmerged_wt.is_dir())
        self.assertTrue(running_wt.is_dir())
        self.assertIn("no eligible artifacts", self.gc())

    def test_unregistered_directory_goes_without_retiring_a_missing_sibling(self):
        directory, wt, branch = self.receipt("orphan", self.repo)
        # git forgot the checkout, the way a repo cloned afresh forgets every old one
        shutil.rmtree(self.repo / ".git" / "worktrees" / "orphan")
        self.assertNotIn(str(wt), self.listed(self.repo))
        self.assertTrue(wt.is_dir())
        self.assertNotIn(str(wt), {item["path"] for item in gc.gc_plan()})
        stale, stale_wt, stale_branch = self.receipt("stale", self.repo)
        shutil.rmtree(stale_wt)
        self.assertIn(str(stale_wt), self.listed(self.repo))
        with nullcontext() if os.geteuid() == 0 else self.closed_sibling("unregistered"):
            out = self.gc()
        self.assertFalse(wt.exists())
        self.assertIn(f"gc: remove merged-worktree {wt}", out)
        self.assertIn("removed 1 merged worktree and 0 smoke sandboxes", out)
        self.assertFalse(self.branch_exists(self.repo, branch))
        self.assertTrue((directory / "result.md").is_file())
        self.assertEqual((self.repo / "tracked").read_text(), "base\n")
        self.assertIn("no eligible artifacts", self.gc())
        self.assertIn(str(stale_wt), self.listed(self.repo))
        self.assertTrue(self.branch_exists(self.repo, stale_branch))
        self.assertTrue(worktrees.stop_checkout(run_record.read_state(stale), self.fail))
        self.assertNotIn(str(stale_wt), self.listed(self.repo))
        self.assertFalse(self.branch_exists(self.repo, stale_branch))

    def test_unregistered_checkout_needs_the_whole_delivered_tree_before_retry(self):
        (self.repo / "sub").mkdir()
        (self.repo / "sub/file").write_text("original")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "nested")
        old = time.time() - 35 * DAY
        directory, wt, branch = self.receipt("topic", self.repo, started_at=old, finished_at=old)
        shutil.rmtree(self.repo / ".git/worktrees/topic")
        git_out = run.git_out

        def publish(repo, *args, **kw):
            result = git_out(repo, *args, **kw)
            if args[:2] == ("worktree", "remove"):
                (wt / "sub").rename(self.root / "saved")
                (wt / "sub").mkdir()
                (wt / "sub/file").write_text("original")
                (wt / "sub/draft").write_text("only copy")
            return result

        with patch.object(run, "git_out", publish):
            gc.sweep(lambda _: None)
        self.assertEqual((wt / "sub/draft").read_text(), "only copy")
        (wt / "sub/draft").unlink()
        (wt / "sub/file").write_text("revision")
        gc.gc(lambda _: None)
        self.assertEqual((wt / "sub/file").read_text(), "revision")
        self.assertTrue((directory / "run.json").is_file())
        self.assertNotIn(str(wt), gc.leftovers())
        (wt / "sub/file").write_text("original")
        self.assert_checkout_retry(directory, wt, branch)

    def test_unregistered_direct_drop_keeps_a_file_opened_during_git(self):
        directory, wt, branch = self.receipt("topic", self.repo)
        shutil.rmtree(self.repo / ".git/worktrees/topic")
        git_out = run.git_out
        opened = []

        def writer(repo, *args, **kw):
            result = git_out(repo, *args, **kw)
            if args[:2] == ("worktree", "remove"):
                opened.append(held.enter_context((wt / "tracked").open("a")))
            return result

        with (ExitStack() as held, patch.object(run, "git_out", writer),
              patch.object(retention, "process_dirs", return_value=[Path("/proc/self").resolve()])):
            self.assertIsNone(worktrees.drop_checkout(run_record.read_state(directory)))
            opened[0].write("draft")
        self.assertEqual((wt / "tracked").read_text(), "base\ndraft")
        self.assertTrue(self.branch_exists(self.repo, branch))

    def test_unregistered_checkout_stops_on_a_save_after_inventory(self):
        directory, wt, branch = self.receipt("topic", self.repo)
        shutil.rmtree(self.repo / ".git/worktrees/topic")
        remove = gc._remove_observed

        def save(tree, observed, **kw):
            (tree / "tracked").write_text("draft")
            return remove(tree, observed, **kw)

        with patch.object(gc, "_remove_observed", save):
            self.assertIsNone(worktrees.drop_checkout(run_record.read_state(directory)))
        self.assertEqual((wt / "tracked").read_text(), "draft")
        self.assertTrue((wt / ".git").is_file())
        self.assertTrue(self.branch_exists(self.repo, branch))

    def test_unregistered_checkout_needs_a_commit_in_the_locked_receipt(self):
        directory, wt, branch = self.receipt("topic", self.repo)
        shutil.rmtree(self.repo / ".git/worktrees/topic")
        state = run_record.read_state(directory)
        with run_record.record(directory) as current:
            del current["delivery_sha"]
        self.assertIsNone(worktrees.drop_checkout(state))
        self.assertTrue(self.branch_exists(self.repo, branch))
        with run_record.record(directory) as current:
            current["review"] = {"head_sha": state["delivery_sha"]}
        self.assert_checkout_retry(directory, wt, branch)

    def test_unregistered_directories_with_broken_git_pointers_keep_their_branches(self):
        admins = self.repo / ".git/worktrees"
        for name, pointer in (("empty", ""), ("malformed", "broken\n"),
                              ("file", "gitdir: tracked/sub\n"), ("directory", "gitdir: .\n"),
                              ("long", f"gitdir: {admins}/" + "x" * 256 + "\n"), ("dangling", None)):
            with self.subTest(name=name):
                _, wt, branch = self.receipt(name, self.repo)
                shutil.rmtree(admins)
                dot = wt / ".git"
                if pointer is None:
                    dot.unlink()
                    dot.symlink_to(admins / name)
                else:
                    dot.write_text(pointer)
                gc.sweep(lambda _: None)
                self.assertEqual((wt / "tracked").read_text(), "base\n")
                self.assertTrue(self.branch_exists(self.repo, branch))

    def test_unregistered_directories_wait_for_remnants_in_worktrees(self):
        _, old, branch = self.receipt("old", self.repo)
        _, cycle, other = self.receipt("cycle", self.repo)
        admins = self.repo / ".git/worktrees"
        head = (admins / "old/HEAD").read_bytes()
        shutil.rmtree(admins)
        (admins / "old").mkdir(parents=True)
        (admins / "old/HEAD").write_bytes(head)
        (admins / "cycle").symlink_to("cycle")
        gc.sweep(lambda _: None)
        for wt, ref in ((old, branch), (cycle, other)):
            self.assertTrue(wt.exists())
            self.assertTrue(self.branch_exists(self.repo, ref))
        shutil.rmtree(admins)
        gc.sweep(lambda _: None)
        for wt, ref in ((old, branch), (cycle, other)):
            self.assertFalse(wt.exists())
            self.assertFalse(self.branch_exists(self.repo, ref))

    def test_unavailable_repositories_keep_checkouts_and_expired_receipts_for_retry(self):
        then = time.time() - 35 * DAY
        _, merged, _ = self.receipt("merged", self.repo)
        directory, old, old_branch = self.receipt("expired", self.other, state="stopped", merged=False,
                                                  started_at=then, finished_at=then)
        moved = self.repo.rename(self.root / "moved")
        dot = (self.other / ".git").rename(self.root / "offline")
        self.assertEqual(gc.sweep(lambda _: None), [])
        gc.gc(lambda _: None)
        for wt in (merged, old):
            self.assertTrue((wt / "tracked").is_file())
            self.assertNotIn(str(wt), gc.leftovers())
        self.assertTrue((directory / "run.json").is_file())
        moved.rename(self.repo)
        dot.rename(self.other / ".git")
        gc.sweep(lambda _: None)
        self.assertFalse(merged.exists())
        for _ in range(2):
            gc.gc(lambda _: None)
        self.assertFalse(old.exists())
        self.assertFalse(directory.exists())
        self.assertTrue(self.branch_exists(self.other, old_branch))

    def test_repository_swapped_before_or_after_worktree_removal_keeps_both_branches(self):
        directory, wt, branch = self.receipt("topic", self.repo)
        self.git(self.repo, "worktree", "lock", str(wt))
        (wt / "draft").write_text("only copy")
        self.git(self.other, "branch", branch)
        moved = self.root / "moved"
        scans = retention.process_paths

        def sweep(before):
            def swap(**kw):
                if wt in kw.get("own_locks", ()) and wt.exists() == before and not moved.exists():
                    self.repo.rename(moved)
                    self.other.rename(self.repo)
                return scans(**kw)

            with patch.object(retention, "process_paths", swap):
                self.assertEqual(gc.sweep(lambda _: None), [])
            self.assertTrue(self.branch_exists(moved, branch))
            self.assertTrue(self.branch_exists(self.repo, branch))
            self.assertTrue((directory / "run.json").is_file())
            self.repo.rename(self.other)
            moved.rename(self.repo)

        sweep(before=True)
        self.assertEqual((wt / "draft").read_text(), "only copy")
        self.git(self.repo, "worktree", "unlock", str(wt))
        sweep(before=False)
        self.assertFalse(wt.exists())

    def test_last_worktree_releases_its_branch_without_inode_generations(self):
        _, wt, branch = self.receipt("last", self.repo)
        with patch.object(fcntl, "ioctl", side_effect=OSError(errno.ENOTTY, "unsupported")):
            gc.sweep(lambda _: None)
        self.assertFalse(wt.exists())
        self.assertFalse(self.branch_exists(self.repo, branch))

    def test_fallback_requires_git_to_open_the_repository_after_the_last_scan(self):
        directory, wt, branch = self.receipt("alpha", self.repo)
        self.receipt("zulu", self.repo, merged=False)
        common = self.repo / ".git"
        shutil.rmtree(common / "worktrees/alpha")
        original = config.open_regular
        for name in ("HEAD", "objects", "refs", "config"):
            with self.subTest(name=name):
                path = common / name
                mode = path.stat().st_mode
                scanned = False

                def read(entry, **kw):
                    nonlocal scanned
                    if entry == common / "worktrees/zulu/gitdir":
                        scanned = True
                        if name != "config":
                            path.chmod(0)
                    return original(entry, **kw)

                def idle(state, locks):
                    if scanned and name == "config":
                        path.chmod(0)
                    return True

                try:
                    with patch.object(config, "open_regular", read):
                        self.assertIsNone(worktrees.stop_checkout(
                            run_record.read_state(directory), lambda _: None, only_if=idle))
                    self.assertTrue(scanned)
                finally:
                    path.chmod(mode)
                self.assertEqual((wt / "tracked").read_text(), "base\n")
                self.assertTrue(self.branch_exists(self.repo, branch))
        self.assertTrue(worktrees.stop_checkout(run_record.read_state(directory), self.fail))
        self.assertFalse(wt.exists())
        self.assertFalse(self.branch_exists(self.repo, branch))

    def assert_checkout_retry(self, directory, wt, branch):
        self.assertEqual((wt / "tracked").read_text(), "base\n")
        self.assertTrue(self.branch_exists(self.repo, branch))
        self.assertTrue(worktrees.stop_checkout(run_record.read_state(directory), self.fail))
        self.assertFalse(wt.exists())
        self.assertFalse(self.branch_exists(self.repo, branch))

    def test_locked_registration_returns_during_last_scan_even_without_worktrees_directory(self):
        directory, wt, branch = self.receipt("topic", self.repo)
        self.git(self.repo, "worktree", "lock", str(wt))
        admins = self.repo / ".git/worktrees"
        saved = admins.rename(self.root / "offline")
        scans = 0

        def idle(state, locks):
            nonlocal scans
            scans += 1
            if scans == 2:
                saved.rename(admins)
            return True

        self.assertIsNone(worktrees.stop_checkout(run_record.read_state(directory),
                                                  lambda _: None, only_if=idle))
        self.git(self.repo, "worktree", "unlock", str(wt))
        self.assert_checkout_retry(directory, wt, branch)

    def test_backlink_changes_while_reading_a_sibling(self):
        self.receipt("sibling", self.repo, merged=False)
        admins = self.repo / ".git/worktrees"
        original, entries = config.open_regular, Path.iterdir

        def ordered(path):
            return iter(sorted(entries(path))) if path == admins else entries(path)

        for name in ("restored", "alias"):
            with self.subTest(name):
                directory, wt, branch = self.receipt(name, self.repo)
                self.git(self.repo, "worktree", "lock", str(wt))
                admin = (admins / name).rename(admins / f"offline-{name}")
                alias = self.root / name
                backlink = admin / "gitdir"
                saved = backlink.rename(self.root / f"{name}-gitdir")
                backlink.write_text(str(alias / ".git") + "\n")

                def restore(path, **kw):
                    if path == admins / "sibling/gitdir":
                        if name == "restored" and saved.exists():
                            saved.rename(backlink)
                        elif name == "alias" and not alias.exists():
                            alias.symlink_to(wt)
                    return original(path, **kw)

                with patch.object(Path, "iterdir", ordered), patch.object(config, "open_regular", restore):
                    self.assertIsNone(worktrees.stop_checkout(run_record.read_state(directory),
                                                              lambda _: None))
                self.assertTrue(Path(backlink.read_text().strip()).parent.samefile(wt))
                shutil.rmtree(admin)
                self.assert_checkout_retry(directory, wt, branch)

    def test_inaccessible_backlink_parent_cannot_rule_out_an_alias(self):
        directory, wt, branch = self.receipt("topic", self.repo)
        self.git(self.repo, "worktree", "lock", str(wt))
        admins = self.repo / ".git/worktrees"
        admin = (admins / "topic").rename(admins / "other")
        parent = self.root / "through"
        parent.mkdir()
        (parent / "alias").symlink_to(wt)
        (admin / "gitdir").write_text(str(parent / "alias/.git") + "\n")
        parent.chmod(0)
        try:
            self.assertIsNone(worktrees.stop_checkout(run_record.read_state(directory), lambda _: None))
        finally:
            parent.chmod(0o755)
        shutil.rmtree(admin)
        self.assert_checkout_retry(directory, wt, branch)

    def test_unreadable_moved_registration_stays_until_the_pointer_is_stale(self):
        directory, wt, branch = self.receipt("topic", self.repo)
        moved = self.repo.rename(self.root / "moved")
        self.git(moved, "worktree", "repair", str(wt))
        self.git(moved, "worktree", "lock", str(wt))
        self.other.rename(self.repo)
        self.git(self.repo, "branch", branch)
        admin = moved / ".git/worktrees/topic"
        admin.chmod(0)
        try:
            self.assertIsNone(worktrees.stop_checkout(run_record.read_state(directory), lambda _: None))
        finally:
            admin.chmod(0o755)
        self.assertTrue(self.branch_exists(moved, branch))
        self.repo.rename(self.other)
        moved.rename(self.repo)
        self.git(self.repo, "worktree", "repair", str(wt))
        shutil.rmtree(self.repo / ".git/worktrees/topic")
        self.assert_checkout_retry(directory, wt, branch)

    def test_repaired_checkout_stays_when_the_recorded_repository_was_replaced(self):
        _, wt, branch = self.receipt("repaired", self.repo)
        moved = self.repo.rename(self.root / "moved")
        self.git(moved, "worktree", "repair", str(wt))
        self.git(moved, "worktree", "lock", str(wt))
        (wt / "tracked").write_text("only copy")
        self.assertEqual(gc.sweep(lambda _: None), [])
        self.make_repo("repo")
        self.assertEqual(gc.sweep(lambda _: None), [])
        self.assertEqual((wt / "tracked").read_text(), "only copy")
        self.assertEqual(self.git(wt, "branch", "--show-current"), branch)

    def test_locked_checkout_under_repair_keeps_its_work_and_branch(self):
        for name in ("missing-head", "nul", "broken"):
            with self.subTest(name=name):
                _, wt, branch = self.receipt(name, self.repo)
                admin = self.repo / ".git/worktrees" / name
                dot = wt / ".git"
                self.git(self.repo, "worktree", "lock", "--reason", "repair", str(wt))
                (wt / "tracked").write_text("only copy")
                if name == "missing-head":
                    (admin / "HEAD").rename(admin / "HEAD.bak")
                elif name == "nul":
                    dot.write_bytes(dot.read_bytes().rstrip() + b"\0")
                else:
                    admin = admin.rename(admin.with_name("broken1"))
                    dot.write_text("broken\n")
                self.assertIn(str(wt), self.listed(self.repo))
                self.assertEqual(gc.sweep(lambda _: None), [])
                self.assertEqual((wt / "tracked").read_text(), "only copy")
                self.assertTrue(self.branch_exists(self.repo, branch))
                self.assertEqual((admin / "locked").read_text().strip(), "repair")

    def test_passed_suite_leaves_no_sandbox(self):
        own = self.sandbox("smoke-20260922-100000", finished=False)
        older = self.sandbox("smoke-20260922-090000")
        self.assertTrue(retention.settle(own, True))
        self.assertFalse(own.exists())
        # a pass takes only its own: the newest failed sandbox is somebody's to read
        self.assertTrue(older.is_dir())
        # The trap hands the suite's exit status to this entry point, and nothing else.
        text = (config.REPO / "tests" / "smoke.sh").read_text()
        self.assertIn("trap 'SMOKE_RC=$?", text)
        self.assertIn('python3 -m agentkit.retention settle "$WORK" "$SMOKE_RC"', text)
        self.assertNotIn("retention finish", text)
        home = self.root / "cli-home"
        box = home / ".agentkit" / "tmp" / "smoke-20260922-110000"
        box.mkdir(parents=True)
        (box / "fixture").write_text("temp\n")
        env = {**os.environ, "HOME": str(home), "PYTHONPATH": str(config.REPO)}
        subprocess.run([sys.executable, "-m", "agentkit.retention", "begin", str(box),
                        "smoke", str(os.getpid())], env=env, check=True)
        subprocess.run([sys.executable, "-m", "agentkit.retention", "settle", str(box), "0"],
                       env=env, check=True)
        self.assertFalse(box.exists())
        self.assertTrue((home / ".agentkit" / "tmp").is_dir())

    def test_failed_sandbox_is_kept_once_and_an_older_one_goes(self):
        older = self.sandbox("smoke-20260922-090000")
        killed = self.sandbox("smoke-20260922-093000", finished=False)
        live = self.sandbox("smoke-20260922-094000", finished=False, live=True)
        bare = config.TMP / "smoke-20260922-095000"
        bare.mkdir()
        newer = self.sandbox("smoke-20260922-120000")
        own = self.sandbox("smoke-20260922-100000", finished=False)
        self.assertTrue(retention.settle(own, False))
        self.assertTrue(own.is_dir())
        self.assertTrue(retention.read_json(retention.marker(own))["finished_at"])
        # an older suite that signed off goes; one that never did -- killed, or alive
        # outside the pid namespace this suite runs in -- one with no receipt, and a
        # later one are not this suite's to take
        self.assertFalse(older.exists())
        self.assertTrue(killed.is_dir())
        self.assertTrue(live.is_dir())
        self.assertTrue(bare.is_dir())
        self.assertTrue(newer.is_dir())
        # the next failure keeps its own and takes this one: one failed sandbox, the newest
        later = self.sandbox("smoke-20260922-130000", finished=False)
        self.assertTrue(retention.settle(later, False))
        self.assertFalse(own.exists())
        self.assertTrue(later.is_dir())
        # the same call through the trap's entry point, with a failing status
        env = {**os.environ, "HOME": str(self.root), "PYTHONPATH": str(config.REPO)}
        home_box = self.root / ".agentkit" / "tmp" / "smoke-20260922-140000"
        home_box.mkdir(parents=True)
        subprocess.run([sys.executable, "-m", "agentkit.retention", "settle", str(home_box), "1"],
                       env=env, check=True)
        self.assertTrue(home_box.is_dir())

    def test_gc_takes_day_old_sandboxes_and_says_what_it_freed(self):
        old = self.sandbox("smoke-old", age=2 * DAY)
        killed = self.sandbox("smoke-killed", finished=False, age=2 * DAY)
        bare = config.TMP / "smoke-bare"
        bare.mkdir()
        (bare / "fixture").write_bytes(b"\0" * 8192)
        for item in (bare, bare / "fixture"):
            os.utime(item, (time.time() - 2 * DAY, time.time() - 2 * DAY))
        young = self.sandbox("smoke-young", age=3600)
        live = self.sandbox("smoke-live", finished=False, live=True, age=2 * DAY)
        other = config.TMP / "update-old.log"
        other.write_text("stream\n")
        os.utime(other, (time.time() - 2 * DAY, time.time() - 2 * DAY))
        dry = self.gc("--dry-run")
        for path in (old, killed, bare):
            self.assertIn(f"gc: would remove smoke-sandbox {path}", dry)
            self.assertTrue(path.is_dir())
        for path in (young, live):
            self.assertNotIn(str(path), dry)
        out = self.gc()
        for path in (old, killed, bare):
            self.assertFalse(path.exists(), path)
        for path in (young, live, other):
            self.assertTrue(path.exists(), path)
        self.assertRegex(out, r"gc: removed 0 merged worktrees and 3 smoke sandboxes, "
                              r"[0-9.]+ [kMG]?B freed")
        self.assertNotIn("no eligible", out)

    def aged(self, path, age):
        """`path` left alone for `age`: a checkout's index too, which git writes on every use."""
        used = [path]
        if os.path.lexists(path / ".git"):
            used += subprocess.run(["git", "-C", str(path), "rev-parse", "--path-format=absolute",
                                    "--git-path", "index"],
                                   capture_output=True, text=True).stdout.splitlines()
        for each in used:
            if os.path.lexists(each):
                os.utime(each, (time.time() - age, time.time() - age))
        return path

    def test_gc_takes_orphan_and_unmerged_worktrees_with_their_reasons(self):
        # One whose repository went: git cannot read it, so its files may be all there is.
        sandbox = self.make_repo("sandbox-repo")
        smoke = config.WT / "20260904-2106-smoke-make-hello-pass"
        self.git(sandbox, "worktree", "add", "-q", str(smoke), "-b", "ak/smoke")
        shutil.rmtree(sandbox)
        self.aged(smoke, 2 * DAY)
        # One registered in a repo that is still here, with no run record either, and the
        # line's detached scratch a killed lander left, its output with it.
        stray = config.WT / "stray"
        self.git(self.repo, "worktree", "add", "-q", str(stray), "-b", "ak/stray")
        self.aged(stray, 2 * DAY)
        scratch = config.WT / "land-scratch"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(scratch))
        (Path(self.git(scratch, "rev-parse", "--absolute-git-dir")) / land.SCRATCH_MARK).touch()
        (scratch / "output").write_text("a killed check's\n")
        self.aged(scratch, 2 * DAY)
        # What a lander or a run killed while making or removing its checkout leaves: an empty
        # folder, one whose `.git` went first, and a checkout still locked as ak's while git
        # made it, detached or on its branch.
        empty, cut, half, half_run = (config.WT / name
                                      for name in ("land-empty", "land-cut", "land-half", "run-half"))
        empty.mkdir()
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(cut))
        (cut / "output").write_text("a killed check's\n")
        (cut / ".git").unlink()
        for wt, *args in ((half, "--detach"), (half_run, "-b", "ak/half")):
            self.git(self.repo, "worktree", "add", "-q", "--lock", "--reason", gitcall.MAKING, str(wt), *args)
        for wt in (empty, cut, half, half_run):
            self.aged(wt, 2 * DAY)
        fresh = config.WT / "fresh"
        self.git(self.repo, "worktree", "add", "-q", str(fresh), "-b", "ak/fresh")
        # A run directory that never got its run.json is no record either; one whose record
        # is being written, or cannot be read, still is.
        bare, writing, unreadable = (config.WT / name for name in ("bare", "writing", "unreadable"))
        for wt in (bare, writing, unreadable):
            self.git(self.repo, "worktree", "add", "-q", str(wt), "-b", "ak/" + wt.name)
            (config.RUNS / wt.name).mkdir()
            (config.RUNS / wt.name / "task.md").write_text("task\n")
        (config.RUNS / "writing" / "run.tmp").write_text("{")
        (config.RUNS / "unreadable" / "run.json").write_text("{")
        for wt in (bare, writing, unreadable):
            self.aged(wt, 2 * DAY)
            self.aged(config.RUNS / wt.name, 2 * DAY)
        # Passed, its merge refused, and a week and a day since: the tree goes, the branch stays.
        failed_merge = dict(merged=False, merge_failed=True,
                            merge_note="required checks failed; the PR is open at x",
                            finished_at=time.time() - 8 * DAY)
        refused, refused_wt, refused_branch = self.receipt("refused", self.repo, **failed_merge)
        # --no-merge ends a delivery without a merge too.
        unasked, unasked_wt, _ = self.receipt("unasked", self.other, merged=False, no_merge=True,
                                              finished_at=time.time() - 9 * DAY)
        recent, recent_wt, _ = self.receipt("recent", self.repo,
                                            **{**failed_merge, "finished_at": time.time() - DAY})
        # A pass whose delivery never ended is the one `ak run resume` still delivers.
        pending, pending_wt, _ = self.receipt("pending", self.other, merged=False,
                                              finished_at=time.time() - 20 * DAY)
        dry = self.gc("--dry-run")
        for wt in (scratch, empty, cut, half, half_run):
            self.assertIn(f"gc: would remove orphan-worktree {wt}: no run record", dry)
        self.assertIn(f"gc: would remove orphan-worktree {stray}: no run record", dry)
        self.assertIn(f"gc: would remove orphan-worktree {bare}: no run record", dry)
        self.assertIn(f"gc: would remove unmerged-worktree {refused_wt}: passed, never merged, "
                      "ended 8 days ago", dry)
        self.assertIn(f"gc: would remove unmerged-worktree {unasked_wt}: passed, never merged, "
                      "ended 9 days ago", dry)
        for wt in (smoke, fresh, recent_wt, pending_wt, writing, unreadable):
            self.assertNotIn(str(wt), dry)
        out = self.gc()
        for wt in (scratch, empty, cut, half, half_run, stray, bare, refused_wt, unasked_wt):
            self.assertFalse(wt.exists(), wt)
        for wt in (half, half_run):
            self.assertNotIn(str(wt), self.listed(self.repo))
        self.assertTrue(self.branch_exists(self.repo, "ak/half"))
        self.assertIn(f"gc: remove unmerged-worktree {refused_wt}: passed, never merged", out)
        self.assertNotIn(str(stray), self.listed(self.repo))
        self.assertNotIn(str(refused_wt), self.listed(self.repo))
        self.assertTrue(self.branch_exists(self.repo, refused_branch))
        for directory in (refused, unasked):
            self.assertTrue((directory / "result.md").is_file())
        for wt in (smoke, fresh, recent_wt, pending_wt, writing, unreadable):
            self.assertTrue(wt.is_dir(), wt)
        self.assertIn("no eligible artifacts", self.gc())

    def seat(self, repo, name):
        """A seat's own checkout of `repo`: on a branch with a commit of its own, made by no run."""
        wt = config.WT / name
        self.git(repo, "worktree", "add", "-q", str(wt), "-b", "seat/" + name)
        (wt / "tracked").write_text(name + "\n")
        self.git(wt, "commit", "-qam", name)
        return wt

    def test_a_seats_checkout_goes_a_day_old_once_git_status_lists_nothing(self):
        # Whether its pull request merged, is open or was never opened: the commits stay in
        # the repository, on the checkout's branch.
        project = self.make_repo("project")
        gone = [self.seat(project, name) for name in ("merged", "open", "unpushed")]
        # What git ignores is output, not work, a killed test's sandbox repository included.
        sandboxed = self.seat(project, "sandboxed")
        (project / ".git" / "info" / "exclude").write_text(".ak-test-sandbox/\nnode_modules/\n")
        (sandboxed / ".ak-test-sandbox").mkdir()
        self.make_repo(sandboxed / ".ak-test-sandbox" / "repo")
        # A worktree of a bare repository, one whose `.git` points back by a relative path or
        # is a link, and one of a repository no project names.
        self.git(self.root, "clone", "-q", "--bare", str(project), str(self.root / "bare.git"))
        bare = config.WT / "bare-worktree"
        self.git(self.root / "bare.git", "worktree", "add", "-q", str(bare), "-b", "seat/bare")
        relative = self.seat(project, "relative")
        (relative / ".git").write_text(
            "gitdir: " + os.path.relpath(project / ".git" / "worktrees" / "relative", relative) + "\n")
        symlinked = self.seat(project, "symlinked")
        (symlinked / ".git").unlink()
        (symlinked / ".git").symlink_to(project / ".git" / "worktrees" / "symlinked")
        split = self.seat(project, "split")
        self.git(split, "update-index", "--split-index")
        # Empty folders a finished bisect, or a private ref and its reflog deleted, leave.
        bisected, unreffed = self.seat(project, "bisected"), self.seat(project, "unreffed")
        self.git(bisected, "bisect", "start", "HEAD", "main")
        self.git(bisected, "bisect", "reset")
        self.git(unreffed, "update-ref", "--create-reflog", "refs/worktree/notes", "HEAD")
        self.git(unreffed, "update-ref", "-d", "refs/worktree/notes")
        # A sparse checkout leaving a committed file out.
        sparse = self.seat(project, "sparse")
        (sparse / "guide").write_text("left out\n")
        self.git(sparse, "add", ".")
        self.git(sparse, "commit", "-qm", "more")
        self.git(sparse, "sparse-checkout", "set", "--no-cone", "/tracked")
        self.assertFalse((sparse / "guide").exists())
        # A file git writes with other line endings than its blob's, and a submodule nobody
        # set up: the empty folder `git worktree add` leaves.
        crlf = self.seat(project, "crlf")
        (crlf / ".gitattributes").write_text("*.bat text eol=crlf\n")
        (crlf / "run.bat").write_text("echo hi\n")
        self.git(crlf, "add", ".")
        self.git(crlf, "commit", "-qm", "bat")
        (crlf / "run.bat").unlink()
        self.git(crlf, "checkout", "--", "run.bat")
        self.assertEqual((crlf / "run.bat").read_bytes(), b"echo hi\r\n")
        modular = self.make_repo("modular")
        self.git(modular, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                 str(self.make_repo("module")), "module")
        self.git(modular, "commit", "-qm", "module")
        uninitialized = self.seat(modular, "uninitialized")
        self.assertEqual(os.listdir(uninitialized / "module"), [])
        standard = [*gone, sandboxed, split, bisected, unreffed, sparse, crlf]
        gone += [sandboxed, bare, relative, symlinked, split, bisected, unreffed, sparse, crlf,
                 uninitialized, self.seat(self.repo, "elsewhere")]
        names = ("dirty", "untracked", "hidden-new", "submodule", "nested", "staged", "mirrored",
                 "gitlinked", "rebasing", "land-seat", "locked", "detached", "intent",
                 "executable", "packaged")
        kept = [self.seat(project, name) for name in names]
        (dirty, untracked, hidden_new, submodule, nested, staged, mirrored, gitlinked, rebasing,
         land_seat, locked, detached, intent, executable, packaged) = kept
        # A repository in a folder git ignores: `git status` lists nothing of its commits.
        (packaged / "node_modules").mkdir()
        self.make_repo(packaged / "node_modules" / "pkg")
        # A committed file staged as deleted, then added back in intent only; and a file its
        # owner may no longer run, others still may.
        (intent / "empty").touch()
        self.git(intent, "add", "empty")
        self.git(intent, "commit", "-qm", "empty")
        self.git(intent, "rm", "-q", "--cached", "empty")
        self.git(intent, "add", "-N", "empty")
        (executable / "tracked").chmod(0o755)
        self.git(executable, "commit", "-qam", "executable")
        (executable / "tracked").chmod(0o655)
        # A submodule set up in its own folder, from a clone already there, holding a branch
        # nothing else has.
        lib = self.make_repo("lib")
        self.git(self.root, "clone", "-q", str(lib), str(nested / "lib"))
        self.git(nested, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "lib")
        self.git(nested, "commit", "-qm", "lib")
        self.git(nested / "lib", "checkout", "-qb", "fix")
        (nested / "lib" / "tracked").write_text("the fix, only here\n")
        self.git(nested / "lib", "-c", "user.name=sweep", "-c", "user.email=s@localhost",
                 "commit", "-qam", "fix")
        self.git(nested / "lib", "checkout", "-q", "main")
        self.assertEqual(self.git(nested, "status", "--porcelain"), "")
        # A rebase paused on a conflict, its resolution not yet committed, also in a checkout
        # named like the line's scratch; a checkout locked against pruning; and a seat's own
        # detached HEAD.
        (project / "tracked").write_text("upstream\n")
        self.git(project, "commit", "-qam", "upstream")
        for wt in (rebasing, land_seat):
            paused = subprocess.run(["git", "-C", str(wt), "rebase", "main"], capture_output=True)
            self.assertEqual(paused.returncode, 1)
            (wt / "tracked").write_text("the seat's resolution\n")
            self.git(wt, "add", "tracked")
        self.git(project, "worktree", "lock", str(locked))
        self.git(detached, "checkout", "-q", "--detach")
        (dirty / "tracked").write_text("not committed\n")
        (untracked / "notes.md").write_text("never added\n")
        # Work `git status` shows once asked: new files the repository's setting hides, and a
        # submodule holding commits of its own.
        self.git(project, "config", "extensions.worktreeConfig", "true")
        self.git(hidden_new, "config", "--worktree", "status.showUntrackedFiles", "no")
        (hidden_new / "notes.md").write_text("never added\n")
        # An edit in a checkout whose git config points its files at a clean copy elsewhere.
        mirror = self.root / "mirror"
        shutil.copytree(mirrored, mirror, ignore=shutil.ignore_patterns(".git"))
        self.git(mirrored, "config", "--worktree", "core.worktree", str(mirror))
        (mirrored / "tracked").write_text("only here\n")
        # A submodule git is told to ignore, holding a commit of its own.
        self.make_repo(gitlinked / "vendor")
        self.git(gitlinked, "add", "vendor")
        self.git(gitlinked, "commit", "-qm", "vendor")
        self.git(gitlinked / "vendor", "commit", "-q", "--allow-empty", "-m", "local only")
        self.git(gitlinked, "config", "--worktree", "diff.ignoreSubmodules", "all")
        self.assertEqual(self.git(gitlinked, "status", "--porcelain"), "")
        # Work only the index holds: staged, then the file put back as committed -- and gc
        # started with another index, the committed one, in its environment.
        clean_index = self.root / "clean.index"
        shutil.copyfile(self.git(staged, "rev-parse", "--path-format=absolute", "--git-path",
                                 "index"), clean_index)
        (staged / "tracked").write_text("staged only\n")
        self.git(staged, "add", "tracked")
        (staged / "tracked").write_text("staged\n")
        component = self.make_repo("component")
        self.git(submodule, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                 str(component), "component")
        self.git(submodule, "commit", "-qm", "component")
        self.git(submodule / "component", "-c", "user.name=sweep", "-c", "user.email=s@localhost",
                 "commit", "-q", "--allow-empty", "-m", "local only")
        self.git(submodule, "commit", "-qam", "component moved")
        # A clone keeps its own branches and stash, merged and clean or not -- its name
        # holding a newline -- and so does one keeping its git directory elsewhere.  One whose
        # git directory moved away, whose `.git` links to storage that moved, or names one gone
        # from ~/.agentkit/wt is unreadable, a repository above it notwithstanding: it stays.
        def clone(wt, *flags):
            self.git(self.root, "clone", "-q", *flags, str(project), str(wt))
            self.git(wt, "checkout", "-qb", "seat/clone")
            return wt
        kept += [clone(config.WT / "clean\nclone", "--no-hardlinks"),
                 clone(config.WT / "separate", "--separate-git-dir", str(self.root / "sep.git"))]
        moved = clone(config.WT / "moved", "--separate-git-dir", str(self.root / "moved.git"))
        (self.root / "moved.git").rename(self.root / "moved-away.git")
        linked = clone(config.WT / "linked", "--separate-git-dir", str(config.WT / "linked.git"))
        (linked / ".git").unlink()
        (linked / ".git").symlink_to(config.WT / "linked.git")
        (config.WT / "linked.git").rename(self.root / "linked-away.git")
        in_wt = clone(config.WT / "in-wt", "--separate-git-dir", str(config.WT / "in-wt.git"))
        shutil.rmtree(config.WT / "in-wt.git")
        self.git(config.HOME, "init", "-q")
        kept += [moved, linked, in_wt]
        heads = {wt: (self.git(wt, "rev-parse", "--path-format=absolute", "--git-common-dir"),
                      self.git(wt, "rev-parse", "HEAD")) for wt in gone}
        for wt in (*gone, *kept):
            self.aged(wt, 2 * DAY)
        dry = self.gc("--dry-run")
        for wt in gone:
            self.assertIn(f"gc: would remove orphan-worktree {wt}: no run record", dry)
        for wt in kept:
            self.assertNotIn(str(wt), dry)
        with patch.dict(os.environ, {"GIT_INDEX_FILE": str(clean_index)}):
            self.gc()
        for wt in standard:
            self.assertNotIn(str(wt), self.listed(project))
        for wt in gone:
            self.assertFalse(wt.exists(), wt)
            self.assertEqual(self.git(wt.parent, "-C", str(heads[wt][0]), "rev-parse",
                                      "seat/" + wt.name.removesuffix("-worktree")), heads[wt][1])
        for wt in kept:
            self.assertTrue(wt.is_dir(), wt)

    def test_a_clean_checkout_of_a_repository_keeping_its_refs_in_a_reftable_goes(self):
        made = subprocess.run(["git", "init", "-q", "--ref-format=reftable", "-b", "main",
                               str(self.root / "reftable")], capture_output=True)
        if made.returncode != 0:
            self.skipTest("this git keeps refs in files only")
        self.git(self.root / "reftable", "config", "user.email", "s@localhost")
        self.git(self.root / "reftable", "config", "user.name", "sweep")
        (self.root / "reftable" / "tracked").write_text("base\n")
        self.git(self.root / "reftable", "add", ".")
        self.git(self.root / "reftable", "commit", "-qm", "base")
        wt = self.aged(self.seat(self.root / "reftable", "reftable-seat"), 2 * DAY)
        self.gc()
        self.assertFalse(wt.exists())
        self.assertTrue(self.branch_exists(self.root / "reftable", "seat/reftable-seat"))

    def test_a_seats_checkout_used_within_a_day_stays_though_its_folder_is_older(self):
        # A commit writes git's index, never the checkout's own folder.
        wt = self.aged(self.seat(self.repo, "in-use"), 2 * DAY)
        (wt / "tracked").write_text("committed just now\n")
        self.git(wt, "commit", "-qam", "just now")
        self.assertLess(wt.stat().st_mtime, time.time() - DAY)
        self.gc()
        self.assertTrue(wt.is_dir())

    def test_a_seats_checkout_goes_though_git_housekeeping_rewrote_its_head_log(self):
        # `git gc` expires every checkout's reflog from the repository, touching none of them.
        wt = self.aged(self.seat(self.repo, "housekept"), 2 * DAY)
        self.git(self.repo, "reflog", "expire", "--all")
        head_log = self.git(wt, "rev-parse", "--path-format=absolute", "--git-path", "logs/HEAD")
        self.assertGreater(os.stat(head_log).st_mtime, time.time() - DAY)
        self.gc()
        self.assertFalse(wt.exists())
        self.assertTrue(self.branch_exists(self.repo, "seat/housekept"))

    def test_a_seats_checkout_whose_head_moved_within_a_day_stays(self):
        # An empty commit, an amend and a soft reset move HEAD and may leave the index alone.
        moves = {"empty": ("commit", "--allow-empty", "-qm", "empty"),
                 "amended": ("commit", "--amend", "-qm", "amended"),
                 "reset": ("reset", "-q", "--soft", "HEAD")}
        seats = {name: self.aged(self.seat(self.repo, name), 2 * DAY) for name in moves}
        with patch.dict(os.environ, {"GIT_COMMITTER_DATE": f"@{int(time.time())}"}):
            for name, move in moves.items():
                self.git(seats[name], *move)
        self.gc()
        for wt in seats.values():
            self.assertTrue(wt.is_dir(), wt)

    def test_a_checkout_ak_makes_is_locked_as_its_own_while_git_makes_it(self):
        # Git writes ak's reason as given, in any language: the checkout's own smudge filter,
        # under a German locale, finds it while git checks the files out.  Once made, the
        # checkout holds its mark and the lock is gone.
        seen = self.root / "seen"
        (self.repo / ".git" / "info" / "attributes").write_text("tracked filter=peek\n")
        self.git(self.repo, "config", "filter.peek.smudge",
                 f"sh -c 'cat \"$(git rev-parse --absolute-git-dir)/locked\" > {seen}; cat'")
        wt = config.WT / "made"
        with patch.dict(os.environ, {"LC_ALL": "de_DE.UTF-8"}):
            self.assertEqual(gitcall.add_worktree(self.repo, wt, "--detach", mark="mark")[0], 0)
        self.assertEqual(seen.read_text(), gitcall.MAKING + "\n")
        own = Path(self.git(wt, "rev-parse", "--absolute-git-dir"))
        self.assertTrue((own / "mark").is_file())
        self.assertFalse((own / "locked").exists())

    def test_a_removed_checkout_frees_its_branch_whatever_its_layout(self):
        # A worktree of a bare repository, and ones whose `.git` points back by a relative path
        # or is a link: once gc removes them, their branch checks out again.
        self.git(self.root, "clone", "-q", "--bare", str(self.repo), str(self.root / "bare.git"))
        bare = config.WT / "bare"
        self.git(self.root / "bare.git", "worktree", "add", "-q", str(bare), "-b", "seat/bare")
        relative, linked = self.seat(self.repo, "relative"), self.seat(self.repo, "linked")
        (relative / ".git").write_text(
            "gitdir: " + os.path.relpath(self.repo / ".git" / "worktrees" / "relative", relative) + "\n")
        (linked / ".git").unlink()
        (linked / ".git").symlink_to(self.repo / ".git" / "worktrees" / "linked")
        for wt in (bare, relative, linked):
            self.aged(wt, 2 * DAY)
        # git's hardening that refuses a bare repository it would only find by looking
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.bareRepository",
                                     "GIT_CONFIG_VALUE_0": "explicit"}):
            self.gc()
        for repo, wt in ((self.root / "bare.git", bare), (self.repo, relative), (self.repo, linked)):
            self.assertFalse(wt.exists(), wt)
            self.git(repo, "worktree", "add", "-q", str(self.root / f"again-{wt.name}"), f"seat/{wt.name}")

    def test_a_tree_gc_cannot_take_is_reported_once_and_never_again(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        # Root's files from a container build: this user cannot empty that directory.
        wt = config.WT / "20260907-0101-root-owned-build"
        locked = self.locked_tree(wt)
        (wt / "src").mkdir()
        (wt / "src" / "ours").write_text("ours\n")
        for path in (wt / "src" / "ours", wt / "src", wt / "build", wt):
            self.aged(path, 2 * DAY)
        out = self.gc()
        self.assertEqual(out.count(f"gc: left {wt}: "), 1, out)
        self.assertIn("Check the remaining files. gc will not try again.", out)
        self.assertFalse((wt / "src").exists())     # what this user owns is gone already
        self.assertTrue((locked / "layer").exists())
        self.assertIn(str(wt), gc.leftovers())
        # The next day's pass neither lists it nor tries it again.
        self.assertNotIn(str(wt), self.gc("--dry-run"))
        self.assertNotIn(str(wt), self.gc())
        self.assertEqual(gc.gc(lambda _message: None, automatic=True), [])

    def locked_tree(self, wt, output="build"):
        """A directory this user cannot empty inside `wt`, the way root's build output is."""
        locked = wt / output / "cache"
        locked.mkdir(parents=True)
        (locked / "layer").write_text("root's\n")
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        return locked

    def partial_checkout(self, wt, output="build"):
        locked = self.locked_tree(wt, output)
        git_out = run.git_out

        def remove(repo, *args, **kw):
            if args != ("worktree", "remove", "--force", str(wt)):
                return git_out(repo, *args, **kw)
            # Git stops at the first error in filesystem order. Keep the build
            # aside and fail the final rmdir, after Git took .git and tracked.
            build = locked.parent.rename(self.root / "build")
            mode = wt.parent.stat().st_mode
            wt.parent.chmod(0o555)
            try:
                return git_out(repo, *args, **kw)
            finally:
                wt.parent.chmod(mode)
                build.rename(locked.parent)

        self.stack.enter_context(patch.object(run, "git_out", remove))
        return locked

    def test_an_unmerged_tree_goes_only_under_its_runs_recovery_lock(self):
        failed_merge = dict(merged=False, merge_failed=True, merge_note="PR is closed",
                            finished_at=time.time() - 8 * DAY)
        directory, wt, _ = self.receipt("locked", self.repo, **failed_merge)
        held, take = [], worktrees.stop_checkout
        def watched(state, log, keep_branch=False, **kw):
            held.append(str(directory) in getattr(run_record._RECOVERY_HELD, "paths", set()))
            return take(state, log, keep_branch=keep_branch, **kw)
        with patch.object(worktrees, "stop_checkout", side_effect=watched):
            self.gc()
        self.assertEqual(held, [True])
        self.assertFalse(wt.exists())
        # A resume that commits `running` after the plan and before the removal keeps it.
        resumed, resumed_wt, _ = self.receipt("resumed", self.repo, **failed_merge)
        planned = [item for item in gc.gc_plan() if item["path"] == str(resumed_wt)]
        self.assertEqual([item["kind"] for item in planned], ["unmerged-worktree"])
        run_record.save_state(resumed, {**run_record.read_state(resumed), "state": "running"})
        with patch.object(gc, "gc_candidates", return_value=iter(planned)):
            self.assertEqual(gc.gc(lambda _message: None), [])
        self.assertTrue(resumed_wt.is_dir())

    def test_every_path_reports_a_tree_it_cannot_empty_once(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        # A failed run's checkout a week old, through the collector's ended-worktree step.
        failed, failed_wt, failed_branch = self.receipt(
            "failed", self.repo, state="fail", verdict="FAIL", merged=False,
            finished_at=time.time() - 8 * DAY)
        self.partial_checkout(failed_wt)
        # A merged checkout, through the sweep `ak run gc` makes past the collector's proof.
        merged, merged_wt, _ = self.receipt("merged", self.other)
        self.partial_checkout(merged_wt)
        out = self.gc()
        for wt in (failed_wt, merged_wt):
            self.assertEqual(out.count(f"gc: left {wt}: "), 1, out)
            self.assertIn(str(wt), gc.leftovers())
            self.assertFalse((wt / "tracked").exists())   # what this user owns is gone
        self.assertTrue(self.branch_exists(self.repo, failed_branch))
        # Neither is listed or tried again, by the collector or by the sweep.
        for again in (self.gc("--dry-run"), self.gc()):
            for wt in (failed_wt, merged_wt):
                self.assertNotIn(str(wt), again)
        self.assertEqual(gc.gc(lambda _message: None, automatic=True), [])
        # A month on, the record goes whole and its reported tree is not tried again.
        now = time.time()
        ancient, ancient_wt, _ = self.receipt(
            "ancient", self.repo, merged=False, merge_note="PR is closed",
            started_at=now - 31 * DAY, finished_at=now - 31 * DAY)
        (ancient_wt / "ours.txt").write_text("would go with any attempt\n")
        # as the first report left it: its pointer gone with what was ours, git's entry pruned
        (ancient_wt / ".git").unlink()
        self.git(self.repo, "worktree", "prune")
        left = gc.leftovers()
        left[str(ancient_wt)] = now
        config._write_json(config.STATE / "gc-leftovers.json", left)
        out = self.gc()
        self.assertIn(f"gc: remove old-run {ancient}", out)
        self.assertFalse(ancient.exists())
        self.assertTrue((ancient_wt / "ours.txt").exists())
        self.assertNotIn(str(ancient_wt), out.replace(f"old-run {ancient}", ""))

    def test_automatic_collection_reports_partial_merged_removals_once(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        old = time.time() - 35 * DAY
        recent = self.receipt("recent", self.repo)
        expired = self.receipt("expired", self.repo, started_at=old, finished_at=old)
        for _, wt, _ in (recent, expired):
            self.partial_checkout(wt, "node_modules")
        messages = []
        with patch.object(gc, "pack_repositories"):
            for _ in range(2):
                gc.gc(messages.append, automatic=True)
        for _, wt, branch in (recent, expired):
            self.assertFalse((wt / ".git").exists())
            self.assertTrue(self.branch_exists(self.repo, branch))
            self.assertIn(str(wt), gc.leftovers())
            self.assertEqual(sum(m.startswith(f"gc: left {wt}:") for m in messages), 1)

    def test_missing_gitfile_keeps_draft_and_expired_receipt_for_retry(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        old = time.time() - 35 * DAY
        directory, wt, branch = self.receipt("draft", self.repo, started_at=old, finished_at=old)
        shutil.rmtree(self.repo / ".git/worktrees" / wt.name)
        (wt / ".git").unlink()
        (wt / "draft").write_text("keep")
        self.locked_tree(wt)
        for collect in (gc.sweep, gc.gc):
            with self.subTest(collect=collect.__name__):
                if collect is gc.gc:
                    (wt / "AGENTS.md").write_text("---\ncleanup: rm -f draft\n---\n")
                collect(lambda _: None)
                self.assertEqual((wt / "draft").read_text(), "keep")
                self.assertFalse((directory / "cleanup.log").exists())
                self.assertTrue((directory / "run.json").is_file())
                self.assertTrue(self.branch_exists(self.repo, branch))
                self.assertNotIn(str(wt), gc.leftovers())

    def test_partial_removal_reports_once_despite_an_unreadable_sibling_gitdir(self):
        if os.geteuid() == 0:
            self.skipTest("root reads a chmod 000 file")
        directory, wt, _ = self.receipt("partial", self.repo)
        locked = self.partial_checkout(wt)
        self.receipt("other", self.repo, merged=False)
        sibling = self.repo / ".git/worktrees/other/gitdir"
        sibling.chmod(0)
        self.addCleanup(sibling.chmod, 0o644)
        messages = []
        gc.sweep(messages.append)
        gc.sweep(messages.append)
        self.assertFalse((wt / ".git").exists())
        self.assertFalse((wt / "tracked").exists())
        self.assertTrue((locked / "layer").is_file())
        self.assertTrue((directory / "run.json").is_file())
        self.assertIn(str(wt), gc.leftovers())
        self.assertEqual(sum(m.startswith(f"gc: left {wt}:") for m in messages), 1)

    def test_draft_saved_before_git_returns_to_cleanup_survives(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        old = time.time() - 35 * DAY
        for replace in (False, True):
            with self.subTest(replace=replace):
                directory, wt, branch = self.receipt(f"late-{replace}", self.repo,
                                                     started_at=old, finished_at=old)
                self.partial_checkout(wt, "node_modules")
                git_out = run.git_out

                def save(repo, *args, **kw):
                    result = git_out(repo, *args, **kw)
                    if args[:2] == ("worktree", "remove") and args[-1] == str(wt):
                        self.assertFalse((wt / ".git").exists())
                        if replace:
                            previous = wt.rename(self.root / "previous")
                            wt.mkdir()
                            (previous / "node_modules").rename(wt / "node_modules")
                        (wt / "draft").write_text("new")
                    return result

                with patch.object(run, "git_out", save):
                    gc.gc(lambda _: None)
                self.assertEqual((wt / "draft").read_text(), "new")
                self.assertEqual((directory / "run.json").exists(), replace)
                self.assertEqual(str(wt) in gc.leftovers(), not replace)
                self.assertTrue(self.branch_exists(self.repo, branch))

    def test_draft_saved_after_partial_checkout_removal_survives(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        stop = worktrees.stop_checkout
        for collect, days in ((gc.sweep, 1), (gc.gc, 35)):
            for error in (False, True):
                with self.subTest(collect=collect.__name__, error=error):
                    stamp = time.time() - days * DAY
                    directory, wt, _ = self.receipt(f"partial-{days}-{error}", self.repo,
                                                    started_at=stamp, finished_at=stamp)
                    self.partial_checkout(wt, "node_modules")
                    messages = []

                    def save(*args, **kw):
                        result = stop(*args, **kw)
                        self.assertIs(result, False)
                        (wt / "draft").write_text("new")
                        if error:
                            raise OSError("checkout removal failed")
                        return result

                    with patch.object(worktrees, "stop_checkout", save):
                        collect(messages.append)
                    self.assertFalse((wt / "tracked").exists())
                    self.assertEqual((wt / "draft").read_text(), "new")
                    self.assertIn(str(wt), gc.leftovers())
                    self.assertEqual(sum(m.startswith(f"gc: left {wt}:") for m in messages), 1)
                    self.assertEqual(directory.exists(), collect is gc.sweep)

    def test_a_refused_removal_is_never_followed_by_one_by_hand(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        # A loop still going refuses its tree, however little of it this user could remove.
        going = config.WT / "going"
        going.mkdir(parents=True)
        (going / "ours.txt").write_text("in use\n")
        self.locked_tree(going)
        state = {"run_id": "going", "state": "fail", "repo": str(self.repo),
                 "worktree": str(going), "branch": "ak/going", **run_record.process_owner(os.getppid())}
        self.assertFalse(gc.drop_tree(state, going, lambda _message: None))
        self.assertTrue((going / "ours.txt").exists())
        # ~/.agentkit/wt reached through a link into ~/code: the month-old record goes, and
        # the tree it names is the owner's, refused and never emptied by hand.
        real = config.CODE / "checkouts"
        real.mkdir(parents=True)
        linked = self.root / "linked-wt"
        linked.symlink_to(real, target_is_directory=True)
        self.stack.enter_context(patch.object(config, "WT", linked))
        tree = linked / "ancient"
        tree.mkdir()
        (tree / "ours.txt").write_text("the owner's\n")
        self.locked_tree(tree)
        directory, now = config.RUNS / "ancient", time.time()
        directory.mkdir()
        run_record.save_state(directory, {"run_id": "ancient", "state": "fail", "verdict": "FAIL",
                                   "repo": str(self.repo), "worktree": str(tree),
                                   "branch": "ak/ancient", "merged": False,
                                   "launched_session": None, "started_at": now - 31 * DAY,
                                   "finished_at": now - 31 * DAY, "pid": DEAD,
                                   "process_identity": None})
        out = self.gc()
        self.assertIn(f"gc: remove old-run {directory}", out)
        self.assertTrue((real / "ancient" / "ours.txt").exists())
        self.assertNotIn("gc: left", out)
        self.assertEqual(gc.leftovers(), {})

    def test_run_removal_rechecks_open_files_after_taking_the_locks(self):
        lock = run_record.recovery_lock
        for kind, repo, days in (("old-run", self.repo, 35),
                                 ("throwaway-run", config.TMP / "smoke", 8)):
            with self.subTest(kind), patch.object(retention, "process_dirs",
                                                  return_value=[Path("/proc") / str(os.getpid())]):
                directory = config.RUNS / kind
                directory.mkdir()
                old = time.time() - days * DAY
                run_record.save_state(directory, {"run_id": kind, "repo": str(repo), "state": "error",
                                                  "started_at": old, "finished_at": old, "pid": DEAD})
                result = directory / "result.md"
                result.write_text("before")

                @contextmanager
                def append_before_lock(path, **kw):
                    with result.open("a") as stream:
                        stream.write(" and after")
                        stream.flush()
                        with lock(path, **kw):
                            yield

                with patch.object(run_record, "recovery_lock", append_before_lock):
                    self.assertNotIn(str(directory), gc.gc(lambda _: None))
                self.assertEqual(result.read_text(), "before and after")
                # Only the collector's own lock descriptors remain on the next pass.
                self.assertIn(str(directory), gc.gc(lambda _: None))

    def test_recovery_lock_cleanup_rechecks_open_output(self):
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        old = time.time() - 9 * DAY
        job = config.JOBS / "acme"
        job.mkdir(parents=True)
        gc.jobs.save_job(job, dict(tasks=[dict(state="passed")], pid=DEAD, finished_at=old))
        (job / "log.txt").write_text("job\n")
        logged, _, _ = self.receipt("archived", self.repo)
        self.receipt("merged", self.repo)
        self.receipt("ended", self.repo, state="fail", verdict="FAIL", merged=False, finished_at=old)
        self.receipt("unmerged", self.repo, merged=False, merge_note="PR closed", finished_at=old)
        (config.RUNS / "orphan").mkdir()
        orphan = config.WT / "orphan"
        orphan.mkdir()
        (orphan / "tracked").write_text("orphan\n")
        self.aged(orphan, 3 * DAY)
        # Idle controls: one with a run lock, and an orphan without a run directory.
        _, idle_wt, _ = self.receipt("idle", self.other)
        bare = config.WT / "orphan-bare"
        bare.mkdir()
        (bare / "tracked").write_text("bare\n")
        self.aged(bare, 3 * DAY)
        targets = {"merged-log": logged / "log.txt", "finished-job": job / "log.txt",
                   **{f"{name}-worktree": config.WT / name / "tracked"
                      for name in ("merged", "ended", "unmerged", "orphan")}}
        plan = gc.gc_plan()
        controls = [next(i for i in plan if i["path"] == str(p)) for p in (idle_wt, bare)]
        lock = run_record.recovery_lock
        for kind, target in targets.items():
            scope = target.parent
            expected = str(target if kind == "merged-log" else scope)
            item = next(i for i in plan if i["kind"] == kind and i["path"] == expected)
            opened = []

            def append_before_lock(directory, **kw):
                if not opened and Path(directory).name == scope.name:
                    opened.append(target.open("a"))
                return lock(directory, **kw)

            batch = [item, *controls] if kind == "merged-log" else [item]
            with (self.subTest(kind),
                  patch.object(gc, "gc_candidates", return_value=batch),
                  patch.object(retention, "process_paths", wraps=retention.process_paths) as scan,
                  patch.object(run_record, "recovery_lock", append_before_lock)):
                removed = gc.gc(lambda _: None)
            self.assertEqual(len(opened), 1)
            stream = opened[0]
            try:
                # The idle controls also check before removing their checkouts and branch.
                self.assertEqual(scan.call_count, len(batch) + (3 if kind == "merged-log" else 0))
                self.assertNotIn(expected, removed)
                if kind == "merged-log":
                    self.assertIn(str(idle_wt), removed)
                    self.assertIn(str(bare), removed)
                    self.assertFalse(idle_wt.exists())
                    self.assertFalse(bare.exists())
                    self.assertFalse((config.RUNS / "orphan-bare").exists())
                    self.assertFalse(target.with_name(target.name + ".gz").exists())
                    stream.write("late\n")
                    stream.flush()
                self.assertEqual(os.fstat(stream.fileno()).st_nlink, 1)
                self.assertTrue(os.path.samefile(stream.name, stream.fileno()))
            finally:
                stream.close()
        # Once released, only the collector's own lock remains and all six clean up.
        removed = gc.gc(lambda _: None)
        for kind, target in targets.items():
            expected = str(target if kind == "merged-log" else target.parent)
            self.assertIn(expected, removed)
            self.assertFalse(target.exists())
        self.assertEqual(gzip.decompress((logged / "log.txt.gz").read_bytes()), b"log\nlate\n")

    def test_collector_keeps_checkouts_opened_during_project_cleanup(self):
        self._declare_cleanup()
        busy = []
        for name, state, merged, days in (("old", "pass", True, 35), ("merged", "pass", True, 2),
                                          ("unmerged", "pass", False, 9), ("ended", "fail", False, 9)):
            then = time.time() - days * DAY
            busy.append(self.receipt(name, self.repo, state=state, merged=merged, no_merge=not merged,
                                     started_at=then, finished_at=then))
        _, idle, idle_branch = self.receipt("idle", self.repo)
        cleanup, opened = worktrees._run_cleanup_line, {}

        def during_cleanup(wt, *args, **kw):
            if wt != idle:
                stream = opened[wt] = self.stack.enter_context((wt / "tracked").open("a"))
                stream.write("edit during cleanup\n")
                stream.flush()
            return cleanup(wt, *args, **kw)

        with (patch.object(retention, "process_dirs", return_value=[Path("/proc") / str(os.getpid())]),
              patch.object(worktrees, "_run_cleanup_line", during_cleanup),
              patch.object(worktrees.worker, "kill_marked")):
            removed = gc.gc(lambda _: None)
        self.assertIn(str(idle), removed)
        self.assertFalse(idle.exists())
        self.assertFalse(self.branch_exists(self.repo, idle_branch))
        listed = self.listed(self.repo)
        for directory, wt, branch in busy:
            with self.subTest(wt.name):
                self.assertTrue(os.path.samefile(wt / "tracked", opened[wt].fileno()))
                self.assertIn(f"worktree {wt}\n", listed)
                self.assertTrue(self.branch_exists(self.repo, branch))
                self.assertTrue((directory / "run.json").is_file())
                self.assertNotIn(str(wt), removed)
                self.assertNotIn(str(directory), removed)

    def _declare_cleanup(self, command="true"):
        (self.repo / "AGENTS.md").write_text(f"---\ncleanup: {command}\n---\n")
        self.git(self.repo, "add", "AGENTS.md")
        self.git(self.repo, "commit", "-qm", "declare cleanup")

    def test_collector_and_sweep_keep_run_output_opened_during_project_cleanup(self):
        self._declare_cleanup()
        self_proc = [Path("/proc") / str(os.getpid())]
        cases = (("old", "pass", True, 35), ("merged", "pass", True, 2),
                 ("unmerged", "pass", False, 9), ("ended", "fail", False, 9))
        runs = {}
        for name, state, merged, days in cases:
            then = time.time() - days * DAY
            directory, wt, branch = self.receipt(
                name, self.repo, state=state, merged=merged, no_merge=not merged,
                started_at=then, finished_at=then)
            runs[wt] = (name, directory, branch, merged)
        _, idle, idle_branch = self.receipt("idle", self.repo)
        cleanup, opened = worktrees._run_cleanup_line, {}
        with ExitStack() as open_files:
            def during_cleanup(wt, *args, **kw):
                if wt in runs:
                    opened[wt] = open_files.enter_context((runs[wt][1] / "result.md").open("a"))
                return cleanup(wt, *args, **kw)

            with (patch.object(retention, "process_dirs", return_value=self_proc),
                  patch.object(worktrees, "_run_cleanup_line", during_cleanup),
                  patch.object(worktrees.worker, "kill_marked")):
                removed = gc.gc(lambda _: None)
            self.assertIn(str(idle), removed)
            self.assertFalse(idle.exists() or self.branch_exists(self.repo, idle_branch))
            for wt, (name, directory, branch, _) in runs.items():
                with self.subTest(name):
                    self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch)
                                    and (directory / "run.json").is_file())
                    opened[wt].write("late edit")
                    opened[wt].flush()
                    self.assertGreater(os.fstat(opened[wt].fileno()).st_nlink, 0)
                    self.assertTrue(os.path.samefile(directory / "result.md", opened[wt].fileno()))
                    self.assertNotIn(str(wt), removed)
                    self.assertNotIn(str(directory), removed)
        with patch.object(retention, "process_dirs", return_value=self_proc), \
                patch.object(worktrees.worker, "kill_marked"):
            later = gc.gc(lambda _: None)
        for wt, (name, directory, branch, merged) in runs.items():
            with self.subTest(release=name):
                self.assertIn(str(directory if name == "old" else wt), later)
                self.assertFalse(wt.exists())
                self.assertEqual(self.branch_exists(self.repo, branch), not merged)
                self.assertEqual((directory / "run.json").exists(), name != "old")

        writer = ("from pathlib import Path\nfiles = []\n"
                  "while line := input():\n    files.append(Path(line).open('a'))\n"
                  "    print('holding', flush=True)\n"
                  "for fh in files:\n    fh.write('second'); fh.close()\n")
        for mode in (False, True, "manual"):
            with self.subTest(mode=mode):
                then = time.time() - 35 * DAY
                directory, wt, branch = self.receipt(
                    f"writer-{mode}", self.repo, started_at=then, finished_at=then)
                _, other_idle, other_branch = self.receipt(f"idle-{mode}", self.other)
                started = []
                with subprocess.Popen(
                        [sys.executable, "-B", "-u", "-c", writer],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
                    def during_writer(path, *args, **kw):
                        if path == wt and not started:
                            print(directory / "result.md", file=proc.stdin, flush=True)
                            self.assertEqual(proc.stdout.readline().strip(), "holding")
                            started.append(path)
                        return cleanup(path, *args, **kw)

                    try:
                        procs = lambda: [Path("/proc") / str(pid) for pid in (os.getpid(), proc.pid)]
                        with (patch.object(retention, "process_dirs", side_effect=procs),
                              patch.object(worktrees, "_run_cleanup_line", during_writer),
                              patch.object(worktrees.worker, "kill_marked"),
                              patch.object(gc, "pack_repositories")):
                            removed = [] if mode == "manual" and self.gc() is not None else gc.gc(
                                lambda _: None, automatic=mode)
                    finally:
                        proc.communicate("\n", timeout=10)
                    self.assertEqual(proc.returncode, 0)
                self.assertEqual(started, [wt])
                self.assertFalse(other_idle.exists() or self.branch_exists(self.other, other_branch))
                self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch)
                                and (directory / "run.json").is_file()
                                and (directory / "result.md").read_text().endswith("second"))
                self.assertNotIn(str(directory), removed)
                with (patch.object(retention, "process_dirs", return_value=self_proc),
                      patch.object(worktrees.worker, "kill_marked"),
                      patch.object(gc, "pack_repositories")):
                    if mode == "manual":
                        self.gc()
                    else:
                        self.assertIn(str(directory), gc.gc(lambda _: None, automatic=mode))
                self.assertFalse(wt.exists() or directory.exists() or self.branch_exists(self.repo, branch))

    def test_cleanup_activity_gate_discounts_only_held_collector_locks(self):
        self._declare_cleanup()
        self_proc = [Path("/proc") / str(os.getpid())]
        cases = (("gc-delivery", "gc", 2, run_record.DELIVERY_LOCK),
                 ("gc-recovery", "gc", 2, run_record.RECOVERY_LOCK),
                 ("sweep-delivery", "sweep", 2, run_record.DELIVERY_LOCK),
                 ("sweep-recovery", "sweep", 2, run_record.RECOVERY_LOCK),
                 ("old-delivery", "gc", 35, run_record.DELIVERY_LOCK),
                 ("old-recovery", "gc", 35, run_record.RECOVERY_LOCK))
        cleanup = worktrees._run_cleanup_line
        for name, runner, days, lock_name in cases:
            with self.subTest(name):
                then = time.time() - days * DAY
                directory, wt, branch = self.receipt(name, self.repo, started_at=then, finished_at=then)
                with ExitStack() as held:
                    def during(path, *args, **kw):
                        if path == wt:
                            held.enter_context((directory / lock_name).open("a"))
                        return cleanup(path, *args, **kw)

                    with (patch.object(retention, "process_dirs", return_value=self_proc),
                          patch.object(worktrees, "_run_cleanup_line", during),
                          patch.object(worktrees.worker, "kill_marked")):
                        removed = gc.sweep(lambda _: None) if runner == "sweep" else gc.gc(lambda _: None)
                    self.assertNotIn(str(wt), removed)
                    self.assertNotIn(str(directory), removed)
                    self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch)
                                    and (directory / "run.json").is_file())
                with patch.object(retention, "process_dirs", return_value=self_proc), \
                        patch.object(worktrees.worker, "kill_marked"):
                    if runner == "sweep":
                        self.assertTrue(gc.sweep(lambda _: None))
                    else:
                        self.assertIn(str(directory if days == 35 else wt), gc.gc(lambda _: None))
                self.assertFalse(wt.exists() or self.branch_exists(self.repo, branch))
                self.assertEqual((directory / "run.json").exists(), days != 35)

    def test_run_output_opened_after_checkout_removal_does_not_veto_branch_cleanup(self):
        self._declare_cleanup()
        self_proc = [Path("/proc") / str(os.getpid())]
        then = time.time() - 35 * DAY
        git_out, stat_fn, lstat_fn = run.git_out, os.stat, os.lstat
        for mode in ("reader", "estale"):
            for collect in (gc.gc, gc.sweep):
                with self.subTest(mode=mode, collect=collect.__name__):
                    directory, wt, branch = self.receipt(
                        f"{mode}-{collect.__name__}", self.repo, started_at=then, finished_at=then)
                    removed, errors, readers = [], [], []
                    with ExitStack() as held:
                        def after_remove(repo, *args, **kw):
                            result = git_out(repo, *args, **kw)
                            if (args[:2] == ("worktree", "remove") and args[-1] == str(wt)
                                    and result[0] == 0 and not wt.exists() and not removed):
                                removed.append(wt)
                                if mode == "reader":
                                    readers.append(held.enter_context((directory / "result.md").open()))
                            return result

                        def fail_once(fn):
                            def lookup(path, *args, **kw):
                                if removed and path in (wt, str(wt)) and not errors:
                                    errors.append(path)
                                    raise OSError(errno.ESTALE, "Stale file handle", str(wt))
                                return fn(path, *args, **kw)
                            return lookup

                        if mode == "estale":
                            held.enter_context(patch.object(os, "stat", fail_once(stat_fn)))
                            held.enter_context(patch.object(os, "lstat", fail_once(lstat_fn)))
                        with (patch.object(run, "git_out", after_remove),
                              patch.object(retention, "process_dirs", return_value=self_proc),
                              patch.object(worktrees.worker, "kill_marked")):
                            collect(lambda _: None)
                    self.assertEqual(len(removed), 1)
                    self.assertEqual(len(errors), 1 if mode == "estale" else 0)
                    self.assertEqual(len(readers), 1 if mode == "reader" else 0)
                    self.assertFalse(wt.exists() or self.branch_exists(self.repo, branch))
                    if collect is gc.gc:
                        self.assertFalse(directory.exists())
                        self.git(self.repo, "switch", "-C", branch)
                        self.git(self.repo, "commit", "-qm", "new work", "--allow-empty")
                        self.git(self.repo, "switch", "main")
                        gc.gc(lambda _: None)
                        self.assertTrue(self.branch_exists(self.repo, branch))

    def test_checkout_lock_errors_leave_work_and_receipt_for_retry(self):
        self_proc = [Path("/proc/self").resolve()]
        self.stack.enter_context(patch.object(retention, "process_dirs", return_value=self_proc))
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        old = time.time() - 35 * DAY
        raw_open, flock = os.open, fcntl.flock
        for error, collect in ((errno.ENOENT, gc.gc), (errno.EMFILE, gc.sweep), (errno.ENOLCK, gc.sweep)):
            name = errno.errorcode[error].lower()
            with self.subTest(name):
                directory, wt, branch = self.receipt(name, self.repo, started_at=old, finished_at=old)
                shutil.rmtree(self.repo / ".git/worktrees" / name)
                (wt / "work").write_text("keep")
                failed = []

                def open_tree(path, flags, *args, **kw):
                    if path == wt and flags & os.O_DIRECTORY and not failed:
                        failed.append(path)
                        raise OSError(error, os.strerror(error), str(path))
                    return raw_open(path, flags, *args, **kw)

                def lock_tree(fd, flags):
                    if not failed and isinstance(fd, int) and os.path.samefile(fd, wt):
                        failed.append(wt)
                        raise OSError(error, os.strerror(error))
                    return flock(fd, flags)

                with (patch.object(fcntl, "flock", lock_tree) if error == errno.ENOLCK
                      else patch.object(os, "open", open_tree)):
                    collect(lambda _: None)
                self.assertEqual(failed, [wt])
                self.assertEqual((wt / "work").read_text(), "keep")
                self.assertTrue((directory / "run.json").is_file())
                self.assertTrue(self.branch_exists(self.repo, branch))
                self.assertNotIn(str(wt), gc.leftovers())
                (wt / "work").unlink()
                collect(lambda _: None)
                self.assertFalse(wt.exists())
                self.assertFalse(self.branch_exists(self.repo, branch))
                self.assertEqual(directory.exists(), collect is gc.sweep)

    def stage_only(self, wt):
        tracked = wt / "tracked"
        original = tracked.read_bytes()
        tracked.write_text("only staged\n")
        self.git(wt, "add", "tracked")
        tracked.write_bytes(original)
        self.assertEqual(self.git(wt, "show", ":tracked"), "only staged")

    def test_automatic_expiry_keeps_undelivered_work_even_from_a_clean_plan(self):
        then = time.time() - 35 * DAY
        for automatic in (False, True):
            tag = "auto" if automatic else "manual"
            with self.subTest(automatic=automatic):
                runs = [self.receipt(f"{tag}-{name}", self.repo, started_at=then, finished_at=then)
                        for name in ("saved", "output", "private", "staged", "uncertain", "switched")]
                saved, output, private, staged, uncertain, switched = (wt for _, wt, _ in runs)
                control, clean, branch = self.receipt(
                    f"{tag}-clean", self.repo, started_at=then, finished_at=then)
                (clean / "__pycache__").mkdir()
                (clean / "__pycache__/generated.pyc").write_bytes(b"cache")
                planned = [item for item in gc.gc_plan(automatic=automatic)
                           if item["kind"] == "old-run"]
                self.assertCountEqual([item["run"] for item in planned],
                                      [str(control), *(str(directory) for directory, _, _ in runs)])
                (saved / "tracked").write_text("draft")
                (output / "build").mkdir()
                (output / "build/draft").write_text("only copy")
                (private / "tracked").write_text("private work")
                self.git(private, "commit", "-qam", "independent work")
                self.stage_only(staged)
                self.git(switched, "switch", "-c", f"{tag}-another")
                index = self.repo / ".git/worktrees" / uncertain.name / "index"
                index.rename(self.root / f"{tag}-index")
                self.assertEqual([item["run"] for item in gc.gc_plan(automatic=automatic)
                                  if item["kind"] == "old-run"], [str(control)])
                pack = {} if automatic else {"side_effect": AssertionError("manual repack")}
                with (patch.object(gc, "gc_candidates", return_value=iter(planned)),
                      patch.object(gc, "gc_due", return_value=automatic),
                      patch.object(gc, "pack_repositories", **pack)):
                    removed = gc.gc(lambda _: None, automatic=automatic)
                self.assertEqual(removed, [str(control)])
                self.assertEqual((config.STATE / "gc.json").exists(), automatic)
                self.assertEqual((config.STATE / "gc.log").exists(), automatic)
                self.assertFalse(clean.exists() or control.exists() or self.branch_exists(self.repo, branch))
                for directory, wt, branch in runs:
                    self.assertTrue((directory / "result.md").is_file() and (wt / ".git").is_file())
                    self.assertTrue(self.branch_exists(self.repo, branch))
                    self.assertIn(f"worktree {wt}\n", self.listed(self.repo))
                    self.assertNotIn(str(wt), gc.leftovers())
                self.assertEqual((saved / "tracked").read_text(), "draft")
                self.assertEqual((output / "build/draft").read_text(), "only copy")
                self.assertEqual(self.git(private, "show", "HEAD:tracked"), "private work")
                self.assertEqual(self.git(staged, "show", ":tracked"), "only staged")

    def test_automatic_expiry_rechecks_after_cleanup_and_retries_a_closed_save(self):
        self._declare_cleanup("printf 'last save' > tracked")
        then = time.time() - 35 * DAY
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                directory, wt, branch = self.receipt(
                    f"topic-{automatic}", self.repo, started_at=then, finished_at=then)
                with patch.object(gc, "pack_repositories"), patch.object(worktrees.worker, "kill_marked"):
                    self.assertEqual(gc.gc(lambda _: None, automatic=automatic), [])
                    self.assertEqual((wt / "tracked").read_text(), "last save")
                    self.assertIn(f"worktree {wt}\n", self.listed(self.repo))
                    self.assertTrue((directory / "result.md").is_file()
                                    and self.branch_exists(self.repo, branch))
                    self.assertNotIn(str(wt), gc.leftovers())
                    (wt / "tracked").write_text("base\n")
                    self.assertEqual(gc.gc(lambda _: None, automatic=automatic), [str(directory)])
                self.assertFalse(wt.exists() or directory.exists() or self.branch_exists(self.repo, branch))

    def test_automatic_expiry_distinguishes_a_moved_registration_from_a_missing_one(self):
        then = time.time() - 35 * DAY
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                directory, wt, branch = self.receipt(
                    f"topic-{automatic}", self.repo, started_at=then, finished_at=then)
                admins = self.repo / ".git/worktrees"
                (admins / wt.name).rename(admins / "moved")
                with patch.object(gc, "pack_repositories"):
                    self.assertEqual(gc.gc_plan(automatic=automatic), [])
                    self.assertEqual(gc.gc(lambda _: None, automatic=automatic), [])
                    self.assertTrue((admins / "moved/index").is_file()
                                    and self.branch_exists(self.repo, branch))
                    shutil.rmtree(admins)
                    self.assertEqual(gc.gc(lambda _: None, automatic=automatic), [str(directory)])
                self.assertFalse(wt.exists() or directory.exists() or self.branch_exists(self.repo, branch))

    def test_automatic_expiry_keeps_unmerged_local_branches(self):
        old = time.time() - 35 * DAY
        base = dict(merged=False, state="error", started_at=old, finished_at=old,
                    verdict=None, delivery_sha=None)
        saved_d, saved_w, saved_b = self.receipt("saved", self.repo, **base)
        (saved_w / "draft").write_text("only copy\n")
        self.assertTrue(worktrees.drop_checkout(run_record.read_state(saved_d), self.fail,
                                                keep_branch=True, run_dir=saved_d))
        same_d, same_w, same_b = self.receipt("same", self.repo, **base)
        draft_d, draft_w, draft_b = self.receipt("draft", self.repo, **base)
        (draft_w / "draft").write_text("unsaved copy\n")
        local_d, local_w, local_b = self.receipt("local", self.repo, **base)
        changed_d, changed_w, changed_b = self.receipt("changed", self.repo, **base)
        missing_d, missing_w, missing_b = self.receipt("missing", self.repo, **base)
        arg_d, arg_w, arg_b = self.receipt("missing-arg", self.repo, **base)
        for d, w in ((local_d, local_w), (changed_d, changed_w), (missing_d, missing_w), (arg_d, arg_w)):
            (w / "tracked").write_text("only copy\n")
            self.git(w, "commit", "-qam", "independent work")
        run_record.save_state(changed_d, {**run_record.read_state(changed_d),
                                          "delivery_sha": self.git(changed_w, "rev-parse", "HEAD")})
        for w in (missing_w, arg_w):
            self.git(self.repo, "worktree", "remove", str(w))
        proc = self.root / "123"
        proc.mkdir()
        (proc / "cmdline").write_bytes(b"editor\0" + os.fsencode(arg_w / "tracked") + b"\0")
        left_d, left_w, left_b = self.receipt("leftover", self.repo, **base)
        (left_w / "tracked").write_text("only copy\n")
        self.git(left_w, "commit", "-qam", "saved before leftover")
        (left_w / "ours.txt").write_text("kept\n")
        (left_w / ".git").unlink()
        self.git(self.repo, "worktree", "prune")
        config._write_json(config.STATE / "gc-leftovers.json", {str(left_w): old})
        int_d, int_w, int_b = self.receipt("interrupted", self.repo, merged=False, state="interrupted",
                                           started_at=old, finished_at=None, interrupted_at=old,
                                           verdict=None, delivery_sha=None, slot_waiting=True)
        (int_w / "half").write_text("wip\n")
        scratch_d, scratch_w = self.scratch("scratch", 35 * DAY)
        merged_d, merged_w, merged_b = self.receipt("merged", self.repo, started_at=old, finished_at=old)

        with patch.object(gc, "pack_repositories"), \
                patch.object(retention, "process_dirs", return_value=[proc]):
            for _ in range(2):
                gc.gc(lambda _: None, automatic=True)
        for d in (saved_d, same_d, draft_d, local_d, changed_d, missing_d, arg_d, left_d, int_d,
                  scratch_d, merged_d):
            self.assertFalse(d.exists(), d)
        for w in (saved_w, same_w, draft_w, local_w, changed_w, missing_w, arg_w, int_w,
                  scratch_w, merged_w):
            self.assertFalse(w.exists(), w)
        self.assertTrue((left_w / "ours.txt").is_file())
        self.assertFalse(self.branch_exists(self.repo, merged_b))
        for b, path, text in ((saved_b, "draft", "only copy"), (same_b, "tracked", "base"),
                              (draft_b, "draft", "unsaved copy"), (local_b, "tracked", "only copy"),
                              (changed_b, "tracked", "only copy"), (missing_b, "tracked", "only copy"),
                              (arg_b, "tracked", "only copy"), (left_b, "tracked", "only copy"),
                              (int_b, "half", "wip")):
            self.assertTrue(self.branch_exists(self.repo, b), b)
            self.assertEqual(self.git(self.repo, "show", f"{b}:{path}"), text)

        # Manual GC keeps unmerged branches on old-run expiry too, including leftovers,
        # and saves checkout edits onto the surviving branch.
        man_d, man_w, man_b = self.receipt("manual-left", self.repo, **base)
        (man_w / "tracked").write_text("only copy\n")
        self.git(man_w, "commit", "-qam", "saved before manual leftover")
        (man_w / ".git").unlink()
        self.git(self.repo, "worktree", "prune")
        config._write_json(config.STATE / "gc-leftovers.json", {str(man_w): old})
        man_ok_d, man_ok_w, man_ok_b = self.receipt("manual-ok", self.repo, **base)
        (man_ok_w / "draft").write_text("manual draft\n")
        gc.gc(lambda _: None)
        self.assertFalse(man_d.exists() or man_ok_d.exists() or man_ok_w.exists())
        self.assertTrue(self.branch_exists(self.repo, man_b) and self.branch_exists(self.repo, man_ok_b))
        self.assertEqual(self.git(self.repo, "show", f"{man_b}:tracked"), "only copy")
        self.assertEqual(self.git(self.repo, "show", f"{man_ok_b}:draft"), "manual draft")

    def test_automatic_collection_only_releases_the_tip_proven_before_checkout_removal(self):
        old = time.time() - 40 * DAY
        original = self.git(self.repo, "rev-parse", "main")
        (self.repo / "tracked").write_text("only copy")
        self.git(self.repo, "add", "tracked")
        saved = self.git(self.repo, "commit-tree", self.git(self.repo, "write-tree"),
                         "-p", original, "-m", "follow up")
        self.git(self.repo, "reset", "--hard", "HEAD")
        moved = {}
        for age in ("recent", "expired"):
            for kind in ("current", "legacy"):
                stamp = old if age == "expired" else time.time() - 60
                directory, wt, branch = self.receipt(
                    f"{age}-{kind}", self.repo, started_at=stamp, finished_at=stamp,
                    delivery_sha=original if kind == "current" else None)
                moved[str(wt)] = directory, branch
        control, clean, unchanged = self.receipt("clean", self.repo, started_at=old, finished_at=old,
                                                 delivery_sha=None)
        git_out = run.git_out

        def publish(repo, *args, **kw):
            result = git_out(repo, *args, **kw)
            if args[:2] == ("worktree", "remove") and args[-1] in moved and result[0] == 0:
                _, branch = moved[args[-1]]
                self.git(repo, "update-ref", f"refs/heads/{branch}", saved, original)
            return result

        with patch.object(gc, "pack_repositories"):
            with patch.object(run, "git_out", publish):
                gc.gc(lambda _: None, automatic=True)
            self.assertFalse(clean.exists() or control.exists() or self.branch_exists(self.repo, unchanged))
            for path, (directory, branch) in moved.items():
                self.assertFalse(Path(path).exists())
                self.assertEqual(self.git(self.repo, "rev-parse", branch), saved)
                if directory.exists():
                    self.assertFalse(run_record.branch_gone(run_record.read_state(directory)))
            with patch.object(time, "time", return_value=time.time() + 40 * DAY):
                gc.gc(lambda _: None, automatic=True)
            for directory, branch in moved.values():
                self.assertFalse(directory.exists())
                self.assertEqual(self.git(self.repo, "show", f"{branch}:tracked"), "only copy")

        # Manual old-run expiry also keeps a branch that moves during checkout removal.
        manual_moved = {}
        for kind in ("current", "legacy"):
            directory, wt, branch = self.receipt(
                f"manual-{kind}", self.repo, started_at=old, finished_at=old,
                delivery_sha=original if kind == "current" else None)
            manual_moved[str(wt)] = directory, branch
        moved.clear()
        moved.update(manual_moved)
        with patch.object(run, "git_out", publish):
            gc.gc(lambda _: None)
        for path, (directory, branch) in manual_moved.items():
            self.assertFalse(Path(path).exists() or directory.exists())
            self.assertEqual(self.git(self.repo, "show", f"{branch}:tracked"), "only copy")

    def test_automatic_collection_refuses_a_fifo_head_before_asking_git(self):
        head = self.repo / ".git/HEAD"
        self._declare_cleanup(f'rm "{head}" && mkfifo "{head}"')
        directory, wt, branch = self.receipt("fifo", self.repo)
        original = head.read_bytes()
        call = gitcall.tool_run

        def guard(cmd, *args, **kw):
            if cmd[:3] == ["git", "-C", str(self.repo)]:
                self.assertFalse(head.is_fifo(), cmd)
            return call(cmd, *args, **kw)

        with patch.object(gc, "pack_repositories"), patch.object(gitcall, "tool_run", guard):
            gc.gc(lambda _: None, automatic=True)
            self.assertTrue(head.is_fifo() and wt.is_dir() and directory.is_dir())
            head.unlink()
            head.write_bytes(original)
            gc.gc(lambda _: None, automatic=True)
        self.assertFalse(wt.exists() or self.branch_exists(self.repo, branch))

    def test_automatic_collection_can_retry_an_unreadable_legacy_tip(self):
        directory, wt, branch = self.receipt("legacy", self.repo, delivery_sha=None)
        call = gitcall.tool_run

        def timeout(cmd, *args, **kw):
            if "rev-parse" in cmd and cmd[-1] == f"refs/heads/{branch}":
                return None, "", "git timed out"
            return call(cmd, *args, **kw)

        with patch.object(gc, "pack_repositories"):
            with patch.object(gitcall, "tool_run", timeout):
                gc.gc(lambda _: None, automatic=True)
            self.assertTrue(directory.is_dir() and wt.is_dir() and self.branch_exists(self.repo, branch))
            gc.gc(lambda _: None, automatic=True)
        self.assertFalse(wt.exists() or self.branch_exists(self.repo, branch))

    def test_automatic_expiry_keeps_local_branch_when_merged_checkout_is_already_gone(self):
        old = time.time() - 45 * DAY
        cases = {}
        for name in ("packed", "loose", "leftover", "same", "gone", "legacy", "argument",
                     "registered", "normal"):
            d, w, b = self.receipt(name, self.repo, started_at=old, finished_at=old)
            cases[name] = (d, w, b)
            if name == "normal":
                continue
            if name == "registered":
                shutil.rmtree(w)
                continue
            if name not in ("same", "gone"):
                (w / "draft").write_text(f"only copy {name}")
                self.git(w, "add", "draft")
                self.git(w, "commit", "-qm", "local work")
            if name in ("legacy", "argument", "leftover"):
                self.git(self.repo, "worktree", "remove", str(w))
            else:
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(gc.stop.cmd_clean([d.name]), 0)
                self.assertFalse(w.exists())
            if name == "gone":
                self.git(self.repo, "branch", "-D", b)
            if name == "packed":
                self.git(self.repo, "pack-refs", "--all", "--prune")
            if name == "leftover":
                config._write_json(config.STATE / "gc-leftovers.json", {str(w): old})

        # Existing protections for staged or ambiguous missing registrations stay intact,
        # including for previously reported leftovers whose directories are now absent.
        left = gc.leftovers()
        reg_cases = {}
        for name in ("staged", "ambig", "left-clean", "left-staged", "left-ambig"):
            d, w, b = self.receipt(name, self.repo, started_at=old, finished_at=old)
            admin = self.repo / ".git/worktrees" / w.name
            if "staged" in name:
                self.stage_only(w)
            shutil.rmtree(w)
            if "ambig" in name:
                shutil.copytree(admin, admin.with_name(f"{name}-copy"))
            if name.startswith("left-"):
                left[str(w)] = old
            reg_cases[name] = (d, w, b, admin)
        config._write_json(config.STATE / "gc-leftovers.json", left)

        proc = self.root / "args/123"
        proc.mkdir(parents=True)
        (proc / "cmdline").write_bytes(b"editor\0" + os.fsencode(cases["argument"][1] / "draft") + b"\0")
        with patch.object(gc, "pack_repositories"), \
                patch.object(retention, "process_dirs", return_value=[proc]):
            for _ in range(2):
                gc.gc(lambda _: None, automatic=True)

        for name, (d, w, b) in cases.items():
            self.assertFalse(w.exists() or d.exists()
                             or (self.repo / ".git/worktrees" / w.name).exists(), name)
            if name in ("normal", "gone"):
                self.assertFalse(self.branch_exists(self.repo, b), name)
            else:
                self.assertTrue(self.branch_exists(self.repo, b), name)
                if name not in ("same", "registered"):
                    self.assertEqual(self.git(self.repo, "show", f"{b}:draft"), f"only copy {name}")
        for name, (d, _w, b, admin) in reg_cases.items():
            protected = name != "left-clean"
            self.assertEqual(
                (d.exists(), admin.exists(), (admin / "index").is_file(), self.branch_exists(self.repo, b)),
                (protected, protected, protected, True), name)
            if not protected:
                self.git(self.repo, "switch", "-q", b)
                self.git(self.repo, "switch", "-q", "main")
            if "ambig" in name:
                shutil.rmtree(admin.with_name(f"{name}-copy"))

        # Manual GC keeps absent checkouts' local branches too, retiring clean registrations
        # while still preserving staged absent registrations with their records.
        man_d, man_w, man_b = self.receipt("manual-gone", self.repo, started_at=old, finished_at=old)
        self.git(self.repo, "worktree", "remove", str(man_w))
        man_left_d, man_left_w, man_left_b = self.receipt(
            "manual-left", self.repo, started_at=old, finished_at=old)
        self.git(self.repo, "worktree", "remove", str(man_left_w))
        man_reg_d, man_reg_w, man_reg_b = self.receipt(
            "manual-left-reg", self.repo, started_at=old, finished_at=old)
        shutil.rmtree(man_reg_w)
        man_staged_d, man_staged_w, man_staged_b = self.receipt(
            "manual-left-staged", self.repo, started_at=old, finished_at=old)
        self.stage_only(man_staged_w)
        shutil.rmtree(man_staged_w)
        config._write_json(config.STATE / "gc-leftovers.json",
                           {str(man_left_w): old, str(man_reg_w): old, str(man_staged_w): old})
        gc.gc(lambda _: None)
        self.assertFalse(man_d.exists() or man_left_d.exists() or man_reg_d.exists())
        self.assertFalse((self.repo / ".git/worktrees" / man_reg_w.name).exists())
        self.assertTrue(man_staged_d.exists()
                        and (self.repo / ".git/worktrees" / man_staged_w.name / "index").is_file())
        self.assertTrue(self.branch_exists(self.repo, man_b)
                        and self.branch_exists(self.repo, man_left_b)
                        and self.branch_exists(self.repo, man_reg_b)
                        and self.branch_exists(self.repo, man_staged_b))

    def test_automatic_stale_plans_keep_branches_when_checkout_is_already_gone(self):
        old = time.time() - 40 * DAY
        recent_d, recent_w, recent_b = self.receipt("recent", self.repo)
        reg_d, reg_w, reg_b = self.receipt("recent-reg", self.repo)
        staged_d, staged_w, staged_b = self.receipt("recent-staged", self.repo)
        ctrl_d, ctrl_w, ctrl_b = self.receipt("recent-ctrl", self.repo)
        exp_d, exp_w, exp_b = self.receipt("expired", self.repo, started_at=old, finished_at=old)
        rem_d, rem_w, rem_b = self.receipt("expired-rm", self.repo, started_at=old, finished_at=old)
        plan = gc.gc_plan(automatic=True)
        self.assertTrue({str(recent_w), str(reg_w), str(staged_w), str(ctrl_w),
                         str(exp_d), str(rem_d)} <= {i["path"] for i in plan})

        for receipt, tree in ((recent_d, recent_w), (exp_d, exp_w)):
            (tree / "later").write_text("post delivery")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(gc.stop.cmd_clean([receipt.name]), 0)
        shutil.rmtree(reg_w)
        self.stage_only(staged_w)
        shutil.rmtree(staged_w)
        (rem_w / "later").write_text("removed without clean")
        self.git(rem_w, "add", "later")
        self.git(rem_w, "commit", "-qm", "local follow-up")
        self.git(self.repo, "worktree", "remove", str(rem_w))

        with patch.object(gc, "pack_repositories"):
            with patch.object(gc, "gc_candidates", return_value=iter(plan)):
                gc.gc(lambda _: None, automatic=True)
            self.assertTrue(exp_d.exists(), "a changed receipt must invalidate the old plan")
            self.assertFalse(rem_d.exists())
            self.assertFalse(ctrl_w.exists() or self.branch_exists(self.repo, ctrl_b))
            self.assertFalse((self.repo / ".git/worktrees" / reg_w.name).exists())
            self.assertTrue(self.branch_exists(self.repo, reg_b))
            self.assertTrue((self.repo / ".git/worktrees" / staged_w.name / "index").is_file()
                            and self.branch_exists(self.repo, staged_b))
            for _ in range(2):
                gc.gc(lambda _: None, automatic=True)
            for branch in (recent_b, exp_b):
                self.assertTrue(self.branch_exists(self.repo, branch))
                self.assertEqual(self.git(self.repo, "show", f"{branch}:later"), "post delivery")
            self.assertEqual(self.git(self.repo, "show", f"{rem_b}:later"), "removed without clean")
            self.assertTrue(recent_d.is_dir() and reg_d.is_dir() and staged_d.is_dir()
                            and ctrl_d.is_dir() and not exp_d.exists())

    def test_automatic_expiry_keeps_receipt_and_checkout_when_save_fails(self):
        old = time.time() - 35 * DAY
        cases = (
            ("unsavable", dict(merged=False, state="error", verdict=None, delivery_sha=None)),
            *((f"nonpass-{end}", dict(merged=True, state=end, verdict=None))
              for end in ("error", "blocked", "fail", "stopped")),
            ("malformed-merged", dict(merged="false", state="pass")),
        )
        for automatic in (False, True):
            tag = "auto" if automatic else "manual"
            with self.subTest(automatic=automatic):
                planted = []
                for name, extra in cases:
                    d, w, b = self.receipt(f"{tag}-{name}", self.repo,
                                           started_at=old, finished_at=old, **extra)
                    (w / "tracked").write_text("staged\n")
                    self.git(w, "add", "tracked")
                    (w / "tracked").write_text("disk\n")
                    planted.append((name, d, w, b))
                with patch.object(gc, "pack_repositories"):
                    for _ in range(2):
                        self.assertEqual(gc.gc(lambda _: None, automatic=automatic), [])
                        for name, d, w, b in planted:
                            self.assertTrue(run_record.read_state(d)["checkout_kept"], name)
                            self.assertEqual(self.git(w, "show", ":tracked"), "staged")
                            self.assertEqual((w / "tracked").read_text(), "disk\n")
                            self.assertTrue(self.branch_exists(self.repo, b))
                            self.assertNotIn(str(w), gc.leftovers())
                    # Unmerged and non-pass failures flow into retry_save without losing work.
                    for _, d, w, b in planted[:-1]:
                        plan = [item for item in gc.gc_plan(automatic=automatic)
                                if item.get("run") == str(d)]
                        self.assertEqual([(item["kind"], item.get("retry_save")) for item in plan],
                                         [("ended-worktree", True)])
                        (w / "tracked").write_text("resolved\n")
                        self.git(w, "add", "tracked")
                    removed = gc.gc(lambda _: None, automatic=automatic)
                    for _, d, w, b in planted[:-1]:
                        self.assertIn(str(w), removed)
                        self.assertFalse(w.exists())
                        self.assertTrue(d.is_dir())
                    expired = gc.gc(lambda _: None, automatic=automatic)
                    for _, d, _, b in planted[:-1]:
                        self.assertIn(str(d), expired)
                        self.assertFalse(d.exists())
                        self.assertEqual(self.git(self.repo, "show", f"{b}:tracked"), "resolved")
                # Remove malformed-merged so the second subtest starts clean.
                _, bad_d, bad_w, _ = planted[-1]
                self.git(self.repo, "worktree", "remove", "--force", str(bad_w))
                shutil.rmtree(bad_d)

    def test_automatic_expiry_keeps_what_a_not_needed_branch_would_not_get(self):
        (self.repo / ".git/info/exclude").write_text("private/\n")
        (self.repo / "node_modules").mkdir()
        (self.repo / "node_modules/pkg.js").write_text("v1")
        self.git(self.repo, "add", "-f", "node_modules")
        self.git(self.repo, "commit", "-qm", "vendor a package")
        old = time.time() - 35 * DAY
        ended = dict(state="not_needed", merged=False, verdict=None, not_needed="done",
                     started_at=old, finished_at=old)
        planted = []
        for name, leaf, extra in (
                ("ignored", "private/notes", {}), ("output", "report.txt", {"artifacts": ["report.txt"]}),
                ("edited-output", "tracked", {"artifacts": ["tracked"]}),
                ("edited-junk", "node_modules/pkg.js", {}), ("staged-only", "venv/notes", {}),
                ("draft", "notes", {}), ("cache", "__pycache__/mod.pyc", {})):
            d, w, b = self.receipt(name, self.repo, **ended, **extra)
            (w / leaf).parent.mkdir(exist_ok=True)
            (w / leaf).write_text("only copy")
            if name == "staged-only":
                self.git(w, "add", "-f", leaf)
                (w / leaf).unlink()
            planted.append((name, leaf, d, w, b))
        with patch.object(gc, "pack_repositories"), patch.object(browser, "close_owned"):
            for _, _, d, w, _ in planted[:-1]:
                worktrees.settle_run(run_record.read_state(d), d)
                self.assertTrue(w.is_dir(), "settlement lost it")
            for _ in range(2):
                gc.gc(lambda _: None, automatic=True)
            preview = self.gc("--automatic", "--dry-run")
            for name, leaf, d, w, b in planted:
                kept = name not in ("draft", "cache")
                with self.subTest(name):
                    self.assertEqual((d.exists(), w.exists()), (kept, kept))
                    self.assertEqual(f"would retry saving old-run {d}" in preview, kept)
                    self.assertTrue(self.branch_exists(self.repo, b))
                    if name == "staged-only":
                        self.assertEqual(self.git(w, "show", f":{leaf}"), "only copy")
                    elif kept:
                        self.assertEqual((w / leaf).read_text(), "only copy")
            self.assertEqual(self.git(self.repo, "show", "ak/draft:notes"), "only copy")
            # The project's own cleanup can be what leaves such a file.
            self._declare_cleanup("mkdir private; printf recovered > private/export")
            d, w, _ = self.receipt("late", self.repo, **ended)
            gc.gc(lambda _: None, automatic=True)
            self.assertTrue(d.is_dir() and (d / "cleanup.log").is_file())
            self.assertEqual((w / "private/export").read_text(), "recovered")

    def test_automatic_expiry_recovers_after_transient_save_failure(self):
        old = time.time() - 40 * DAY
        cases = []
        for end in ("interrupted", "not_needed", "pass", "error", "fail", "blocked", "stopped"):
            d, w, b = self.receipt(end, self.repo, state=end, merged=False, started_at=old,
                                   finished_at=old if end in ("pass", "not_needed") else None,
                                   interrupted_at=old)
            lock = self.repo / ".git/worktrees" / w.name / "index.lock"
            lock.touch()
            cases.append((d, w, b, lock))
        with patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
            preview = self.gc("--automatic", "--dry-run")
            manual_preview = self.gc("--dry-run")
            for d, w, b, lock in cases:
                self.assertTrue(run_record.read_state(d)["checkout_kept"])
                self.assertIn(f"would retry saving old-run {d}", preview)
                self.assertIn(f"would retry saving old-run {d}", manual_preview)
                lock.unlink()
            # A stale retry plan still spares a pending run.tmp or delivery.tmp write.
            stale = gc.gc_plan(automatic=True)
            held = [(cases[0][0], cases[0][1], cases[0][0] / "run.tmp"),
                    (cases[1][0], cases[1][1], cases[1][0] / "delivery.tmp")]
            for _, _, tmp in held:
                tmp.write_text("{}")
            with patch.object(gc, "gc_candidates", return_value=iter(stale)):
                gc.gc(lambda _: None, automatic=True)
            for d, w, tmp in held:
                self.assertTrue(tmp.is_file() and d.is_dir() and w.is_dir(), tmp)
                tmp.unlink()
            for _ in range(2):
                gc.gc(lambda _: None, automatic=True)
            for d, w, b, _ in cases:
                self.assertFalse(d.exists() or w.exists(), b)
                self.assertTrue(self.branch_exists(self.repo, b), b)
            self.assertEqual(gc.gc_plan(automatic=True), [])

            md, mw, mb = self.receipt("manual-retry", self.repo, state="interrupted", merged=False,
                                      started_at=old, finished_at=None, interrupted_at=old)
            (mw / "draft").write_text("saved on retry")
            mlock = self.repo / ".git/worktrees" / mw.name / "index.lock"
            mlock.touch()
            self.assertEqual(gc.gc(lambda _: None), [])
            self.assertTrue(run_record.read_state(md)["checkout_kept"])
            self.assertIn(f"would retry saving old-run {md}", self.gc("--dry-run"))
            mlock.unlink()
            self.assertEqual(gc.gc(lambda _: None), [str(md)])
            self.assertFalse(md.exists() or mw.exists())
            self.assertEqual(self.git(self.repo, "show", f"{mb}:draft"), "saved on retry")

            # A stale merged-worktree plan whose receipt turns unmerged keeps checkout and branch.
            d, w, b = self.receipt("retracted", self.repo)
            (w / "draft").write_text("only copy")
            self.git(w, "add", "draft")
            self.git(w, "commit", "-qm", "delivery")
            s = {**run_record.read_state(d), "delivery_sha": self.git(w, "rev-parse", "HEAD")}
            run_record.save_state(d, s)
            plan = [x for x in gc.gc_plan(automatic=True) if x["kind"] == "merged-worktree"]
            with run_record.recovery_lock(d):
                run_record.save_state(d, {**s, "merged": False})
            with patch.object(gc, "gc_candidates", return_value=iter(plan)):
                self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
            self.assertTrue(w.is_dir() and self.branch_exists(self.repo, b))
            self.assertEqual(self.git(self.repo, "show", f"{b}:draft"), "only copy")

    def test_automatic_expiry_leaves_branch_during_update_refs_rebase(self):
        old = time.time() - 35 * DAY
        (self.repo / "tracked").write_text("second\n")
        self.git(self.repo, "commit", "-qam", "second")
        d, w, b = self.receipt("topic", self.repo, state="error", merged=False,
                               started_at=old, finished_at=old, verdict=None, delivery_sha=None)
        self.git(self.repo, "worktree", "remove", str(w))
        self.git(self.repo, "switch", "-qc", "feature")
        (self.repo / "extra").write_text("feature\n")
        self.git(self.repo, "add", "extra")
        self.git(self.repo, "commit", "-qm", "feature")
        paused = subprocess.run(["git", "-C", str(self.repo), "rebase", "--force-rebase",
                                 "--update-refs", "--exec", "test -e extra", "main^"],
                                capture_output=True, text=True)
        self.assertNotEqual(paused.returncode, 0)
        self.assertIn(f"refs/heads/{b}", (self.repo / ".git/rebase-merge/update-refs").read_text())
        with patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [str(d)])
        self.assertFalse(d.exists())
        self.assertTrue(self.branch_exists(self.repo, b))
        continued = subprocess.run(["git", "-C", str(self.repo), "rebase", "--continue"],
                                   capture_output=True, text=True)
        self.assertEqual(continued.returncode, 0, continued.stderr)

    def test_automatic_gone_job_keeps_unmerged_work_through_later_passes(self):
        base_now = time.time()
        unmerged = dict(merged=False, job_id="acme", verdict=None, delivery_sha=None)
        saved_d, saved_w, saved_b = self.receipt("saved", self.repo, state="error", **unmerged)
        (saved_w / "draft").write_text("only copy")
        self.assertTrue(worktrees.drop_checkout(run_record.read_state(saved_d), self.fail,
                                                keep_branch=True, run_dir=saved_d))
        self.assertEqual(self.git(self.repo, "show", f"{saved_b}:draft"), "only copy")

        live_d, live_w, live_b = self.receipt("live", self.repo, state="running", finished_at=None,
                                              **unmerged)
        (live_w / "draft").write_text("live copy")

        unsavable_d, unsavable_w, unsavable_b = self.receipt("unsavable", self.repo, state="error",
                                                             **unmerged)
        (unsavable_w / "tracked").write_text("staged\n")
        self.git(unsavable_w, "add", "tracked")
        (unsavable_w / "tracked").write_text("disk\n")

        merged_d, merged_w, merged_b = self.receipt("merged", self.repo, job_id="acme")

        job = config.JOBS / "acme"
        job.mkdir()
        gc.jobs.save_job(job, dict(job_id=job.name, started_at=base_now, pid=DEAD, tasks=[
            dict(name="saved.md", state="running", run_id=saved_d.name),
            dict(name="live.md", state="running", run_id=live_d.name),
            dict(name="unsavable.md", state="running", run_id=unsavable_d.name),
            dict(name="merged.md", state="merged", run_id=merged_d.name),
            dict(name="queued.md", state="queued", run_id=None),
        ]))

        @contextmanager
        def env(days):
            with (patch.object(gc, "pack_repositories"),
                  patch.object(time, "time", return_value=base_now + days * DAY),
                  patch.object(gc.stop, "_stop_processes"),
                  patch.object(orch, "stop_scope"),
                  patch.object(run_record, "process_active", return_value=False),
                  patch.object(gc.handback, "redress_seat"),
                  patch.object(browser, "close_owned")):
                yield

        # A write arriving after planning vetoes the automatic stop under the job lock.
        with env(35):
            stale = [item for item in gc.gc_plan(automatic=True) if item["kind"] == "gone-job"]
            self.assertEqual([item["job"] for item in stale], [str(job)])
            log = job / "log.txt"
            log.write_text("resumed\n")
            os.utime(log, (base_now + 35 * DAY, base_now + 35 * DAY))
            said = []
            with patch.object(gc, "gc_candidates", return_value=iter(stale)):
                self.assertEqual(gc.gc(said.append, automatic=True), [])
            self.assertFalse(any("gone-job" in line for line in said))
            self.assertIsNone(gc.jobs.read_job(job).get("finished_at"))
            os.utime(log, (base_now, base_now))
            os.utime(job, (base_now, base_now))

            said = []
            removed = gc.gc(said.append, automatic=True)
        self.assertIn(str(job), removed)
        self.assertIn(f"gc: stop gone-job {job}: the job's launcher gone and nothing "
                      "written for 30 days", said)
        receipt = gc.jobs.read_job(job)
        self.assertEqual(receipt["finished_at"], base_now + 35 * DAY)
        self.assertEqual([task["state"] for task in receipt["tasks"]],
                         ["stopped", "stopped", "stopped", "merged", "stopped"])
        for directory in (saved_d, live_d, unsavable_d):
            state = run_record.read_state(directory)
            self.assertEqual(state["state"], "stopped")
            self.assertTrue(state["stop_kept"])
        self.assertTrue(self.branch_exists(self.repo, saved_b))
        self.assertEqual(self.git(self.repo, "show", f"{saved_b}:draft"), "only copy")
        self.assertEqual((live_w / "draft").read_text(), "live copy")
        self.assertEqual((unsavable_w / "tracked").read_text(), "disk\n")
        self.assertEqual(self.git(unsavable_w, "show", ":tracked"), "staged")
        # Normal merged cleanup still drops the merged task's checkout, branch and record.
        self.assertFalse(merged_d.exists() or merged_w.exists()
                         or self.branch_exists(self.repo, merged_b))

        # Eight days later: the finished job goes, the live checkout saves to its branch,
        # and the unsavable checkout stays put for recovery.
        with env(43):
            gc.gc(lambda _: None, automatic=True)
        self.assertFalse(job.exists() or live_w.exists())
        self.assertEqual(self.git(self.repo, "show", f"{saved_b}:draft"), "only copy")
        self.assertEqual(self.git(self.repo, "show", f"{live_b}:draft"), "live copy")
        self.assertTrue(run_record.read_state(unsavable_d)["checkout_kept"])
        self.assertEqual((unsavable_w / "tracked").read_text(), "disk\n")
        self.assertEqual(self.git(unsavable_w, "show", ":tracked"), "staged")

        # Thirty-five days after the stop: expired run records drop without losing saved branches,
        # while the unsavable checkout remains until resolved.
        with env(70):
            gc.gc(lambda _: None, automatic=True)
        self.assertFalse(saved_d.exists() or live_d.exists())
        self.assertEqual(self.git(self.repo, "show", f"{saved_b}:draft"), "only copy")
        self.assertEqual(self.git(self.repo, "show", f"{live_b}:draft"), "live copy")
        self.assertTrue(unsavable_d.is_dir() and unsavable_w.is_dir())
        (unsavable_w / "tracked").write_text("resolved\n")
        self.git(unsavable_w, "add", "tracked")
        with env(70):
            for _ in range(2):
                gc.gc(lambda _: None, automatic=True)
        self.assertFalse(unsavable_d.exists() or unsavable_w.exists())
        self.assertEqual(self.git(self.repo, "show", f"{unsavable_b}:tracked"), "resolved")

        # Manual collection and manual stops still drop branches when not kept.
        for label in ("manual-gc", "manual-stop"):
            with self.subTest(label):
                d, w, b = self.receipt(label, self.repo, state="error", merged=False,
                                       job_id=label, verdict=None, delivery_sha=None)
                (w / "draft").write_text("only copy")
                self.assertTrue(worktrees.drop_checkout(run_record.read_state(d), self.fail,
                                                        keep_branch=True, run_dir=d))
                j = config.JOBS / label
                j.mkdir()
                gc.jobs.save_job(j, dict(job_id=j.name, started_at=base_now, pid=DEAD, tasks=[
                    dict(name=f"{label}.md", state="running", run_id=d.name)]))
                with env(35):
                    if label == "manual-gc":
                        self.assertIn(str(j), gc.gc(lambda _: None))
                    else:
                        with redirect_stdout(io.StringIO()):
                            self.assertEqual(stop.cmd_stop([j.name]), 0)
                self.assertFalse(self.branch_exists(self.repo, b))

    @contextmanager
    def closed_sibling(self, tag):
        if os.geteuid() == 0:
            self.skipTest("root reads a chmod 000 directory")
        alpha = self.seat(self.repo, f"alpha-{tag}")
        self.stage_only(alpha)
        alpha.chmod(0)
        try:
            yield
        finally:
            alpha.chmod(0o755)
        self.assertTrue((self.repo / ".git/worktrees" / alpha.name / "index").is_file())
        self.assertTrue((alpha / ".git").is_file())
        self.assertEqual(self.git(alpha, "show", ":tracked"), "only staged")

    def test_git_refusal_keeps_the_checkout_and_its_staged_edit(self):
        _, wt, branch = self.receipt("refused", self.repo)
        self.stage_only(wt)
        git_out = run.git_out
        attempts = []

        def decline(repo, *args, **kw):
            if args[:2] == ("worktree", "remove"):
                attempts.append(args[-1])
                return 128, "refused"
            return git_out(repo, *args, **kw)

        with patch.object(run, "git_out", decline):
            self.assertEqual(gc.sweep(lambda _: None), [])
        self.assertEqual(attempts, [str(wt)])
        self.assertEqual((wt / "tracked").read_text(), "base\n")
        self.assertEqual(self.git(wt, "show", ":tracked"), "only staged")
        self.assertTrue(self.branch_exists(self.repo, branch))
        self.assertNotIn(str(wt), gc.leftovers())

    def test_locked_checkout_with_build_output_and_closed_sibling_can_retry(self):
        with self.closed_sibling("locked"):
            _, wt, branch = self.receipt("locked", self.repo)
            self.partial_checkout(wt)
            self.git(self.repo, "worktree", "lock", "--reason", "keep me", str(wt))
            self.assertEqual(gc.sweep(lambda _: None), [])
            self.assertEqual((self.repo / ".git/worktrees/locked/locked").read_text().strip(), "keep me")
            self.assertTrue(self.branch_exists(self.repo, branch))
            self.assertEqual((wt / "tracked").read_text(), "base\n")
            self.assertTrue((wt / ".git").is_file())
            self.assertNotIn(str(wt), gc.leftovers())
            self.git(self.repo, "worktree", "unlock", str(wt))
            gc.sweep(lambda _: None)
            self.assertFalse((wt / "tracked").exists())
            self.assertIn(str(wt), gc.leftovers())

    def test_successful_merged_removal_keeps_closed_siblings_staged_work(self):
        self_proc = [Path("/proc") / str(os.getpid())]
        for collect in (gc.sweep, gc.gc, worktrees.stop_checkout):
            with self.subTest(collect=collect.__name__), self.closed_sibling(collect.__name__):
                directory, beta, branch = self.receipt(f"beta-{collect.__name__}", self.repo)
                with (patch.object(retention, "process_dirs", return_value=self_proc),
                      patch.object(run, "git", wraps=run.git) as git_call):
                    if collect is worktrees.stop_checkout:
                        shutil.rmtree(beta)
                        self.assertIn(str(beta), self.listed(self.repo))
                        self.assertTrue(collect(run_record.read_state(directory), lambda _: None))
                    else:
                        collect(lambda _: None)
                self.assertFalse(any(call.args[1:3] == ("worktree", "prune")
                                     for call in git_call.call_args_list))
                self.assertFalse(beta.exists())
                self.assertFalse(self.branch_exists(self.repo, branch))
                self.assertNotIn(str(beta), self.listed(self.repo))

    def test_expiry_keeps_missing_checkouts_staged_work_with_or_without_a_stale_argument(self):
        old = time.time() - 35 * DAY
        runs = [self.receipt(name, self.repo, started_at=old, finished_at=old)
                for name in ("idle", "argument")]
        for _, wt, _ in runs:
            self.stage_only(wt)
            shutil.rmtree(wt)
        proc = self.root / "123"
        proc.mkdir()
        (proc / "cmdline").write_bytes(b"editor\0" + os.fsencode(runs[1][1] / "tracked") + b"\0")
        with (patch.object(retention, "process_dirs", return_value=[proc]),
              patch.object(gc, "pack_repositories"), worktrees.removal_pass() as refused):
            gc.gc(lambda _: None)
            for directory, wt, branch in runs:
                self.assertTrue({directory, wt} <= refused)
                self.assertTrue((directory / "run.json").is_file())
                self.assertTrue(self.branch_exists(self.repo, branch))
                admin = self.repo / ".git/worktrees" / wt.name
                self.assertEqual(self.git(self.repo, f"--git-dir={admin}", "show", ":tracked"),
                                 "only staged")

    def test_missing_checkout_waits_for_an_idle_index_and_keeps_private_modules(self):
        old = time.time() - 35 * DAY
        directory, wt, branch = self.receipt("busy", self.repo, started_at=old, finished_at=old)
        admin = self.repo / ".git/worktrees/busy"
        shutil.rmtree(wt)
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc/self").resolve()]))
        for name in ("index.lock", "modules/draft/HEAD"):
            path = admin / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("keep")
            gc.gc(lambda _: None)
            self.assertEqual(path.read_text(), "keep")
            self.assertTrue((admin / "index").is_file())
            self.assertTrue(self.branch_exists(self.repo, branch))
            self.assertTrue((directory / "run.json").is_file())
            path.unlink()
        shutil.rmtree(admin / "modules")
        with (admin / "index").open("rb"):
            gc.gc(lambda _: None)
            self.assertTrue((admin / "index").is_file())
        self.assertIn(str(directory), gc.gc(lambda _: None))
        self.assertFalse(admin.exists())
        self.assertTrue(self.branch_exists(self.repo, branch))

    def test_missing_checkout_rechecks_the_proof_after_comparing_the_index(self):
        tool = gitcall.tool_run
        for change in ("index", "duplicate", "tip", "returned", "repository"):
            with self.subTest(change=change), ExitStack() as stack:
                repo = self.seat(self.repo, "linked") if change == "repository" else self.repo
                directory, wt, branch = self.receipt(change, repo)
                admin = self.repo / ".git/worktrees" / change
                if change == "index":
                    self.stage_only(wt)
                    staged = (admin / "index").read_bytes()
                    self.git(wt, "reset", "-q")
                    # The staged index can have the same size and be saved in the same clock tick.
                    index = (admin / "index").stat()
                    fingerprint = retention._stat_fingerprint

                    def same_tick(info):
                        value = fingerprint(info)
                        return value[:-2] + (0, 0) if os.path.samestat(index, info) else value

                    stack.enter_context(patch.object(retention, "_stat_fingerprint", same_tick))
                shutil.rmtree(wt)
                compared = []

                def during(cmd, **kw):
                    result = tool(cmd, **kw)
                    if "diff-index" in cmd and not compared:
                        self.assertEqual(result[0], 0)
                        compared.append(change)
                        if change == "index":
                            (admin / "index").write_bytes(staged)
                        elif change == "duplicate":
                            shutil.copytree(admin, admin.with_name("second"))
                        elif change == "tip":
                            self.git(repo, "commit", "-qm", "advance", "--allow-empty")
                            self.git(repo, "update-ref", f"refs/heads/{branch}", "HEAD")
                        elif change == "returned":
                            wt.mkdir()
                            (wt / "draft").write_text("new")
                        else:
                            repo.rename(self.root / "moved")
                            self.other.rename(repo)
                            self.git(repo, "branch", branch)
                    return result

                with patch.object(gitcall, "tool_run", during):
                    self.assertIsNone(worktrees.stop_checkout(run_record.read_state(directory),
                                                              lambda _: None, missing_only=True))
                self.assertEqual(compared, [change])
                self.assertTrue((admin / "index").is_file())
                if change == "index":
                    self.assertEqual((admin / "index").read_bytes(), staged)
                self.assertTrue(self.branch_exists(self.repo, branch))
                if change == "repository":
                    self.assertTrue(self.branch_exists(repo, branch))
                if change == "returned":
                    self.assertEqual((wt / "draft").read_text(), "new")

    def test_missing_checkout_verifies_the_repository_again_before_releasing_the_branch(self):
        repo = self.seat(self.repo, "linked")
        directory, wt, branch = self.receipt("removed", repo)
        admin = self.repo / ".git/worktrees/removed"
        shutil.rmtree(wt)
        self.git(self.other, "branch", branch)
        remove = gc._remove_observed

        def replace(path, *args, **kw):
            done = remove(path, *args, **kw)
            if path == admin:
                repo.rename(self.root / "original")
                self.other.rename(repo)
            return done

        state = run_record.read_state(directory)
        with patch.object(gc, "_remove_observed", replace):
            self.assertIsNone(worktrees.stop_checkout(state, lambda _: None))
        self.assertFalse(admin.exists())
        self.assertTrue(self.branch_exists(repo, branch))
        self.assertTrue(self.branch_exists(self.repo, branch))
        repo.rename(self.other)
        (self.root / "original").rename(repo)
        self.assertTrue(worktrees.stop_checkout(state, self.fail))
        self.assertFalse(self.branch_exists(self.repo, branch))

    def test_orphan_removal_keeps_closed_siblings_staged_work(self):
        self_proc = [Path("/proc/self").resolve()]
        for automatic in (False, True):
            tag = "auto" if automatic else "manual"
            with self.subTest(automatic=automatic), self.closed_sibling(tag):
                beta = self.aged(self.seat(self.repo, f"beta-{tag}"), 2 * DAY)
                making = config.WT / f"making-{tag}"
                self.git(self.repo, "worktree", "add", "-q", "--lock", "--reason", gitcall.MAKING,
                         str(making), "-b", f"seat/making-{tag}")
                self.aged(making, 2 * DAY)
                with (patch.object(retention, "process_dirs", return_value=self_proc),
                      patch.object(gc, "pack_repositories"),
                      patch.object(run, "git", wraps=run.git) as git_call):
                    gc.gc(lambda _: None, automatic=automatic)
                self.assertFalse(any(call.args[1:3] == ("worktree", "prune")
                                     for call in git_call.call_args_list))
                for wt in (beta, making):
                    self.assertFalse(wt.exists())
                    self.assertNotIn(str(wt), self.listed(self.repo))
                    self.assertFalse((self.repo / ".git/worktrees" / wt.name).exists())
                    self.assertTrue(self.branch_exists(self.repo, f"seat/{wt.name}"))
                    self.git(self.repo, "switch", "-q", f"seat/{wt.name}")
                    self.git(self.repo, "switch", "-q", "main")

    def test_orphan_keeps_an_index_saved_after_clean_status(self):
        draft = self.repo / "draft"
        draft.write_text("staged only")
        blob = self.git(self.repo, "hash-object", "-w", str(draft))
        write, remove = gc._write_leftovers, gc._remove_observed
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                early, late, idle = [self.aged(self.seat(self.repo, f"{name}-{automatic}"), 2 * DAY)
                                     for name in ("early", "late", "idle")]
                admins = self.repo / ".git/worktrees"

                def stage(wt):
                    self.git(wt, "update-index", "--add", "--cacheinfo", f"100644,{blob},tracked")

                def during_check(current, add=None):
                    if add == early:
                        stage(early)
                    return write(current, add)

                def during_remove(path, observed, **kw):
                    if path == late:
                        stage(late)
                    return remove(path, observed, **kw)

                with (patch.object(gc, "_write_leftovers", during_check),
                      patch.object(gc, "_remove_observed", during_remove),
                      patch.object(gc, "pack_repositories")):
                    gc.gc(lambda _: None, automatic=automatic)
                self.assertFalse((admins / idle.name).exists())
                for wt in (early, late):
                    staged = self.git(self.repo, f"--git-dir={admins / wt.name}", "show", ":tracked")
                    self.assertEqual(staged, "staged only")

    def test_orphan_registration_defers_for_replacement_lock_change_or_uncertainty(self):
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc/self").resolve()]))
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        (self.repo / ".git/info/exclude").write_text("ignored.txt\n")
        returned = self.aged(self.seat(self.repo, "returned"), 2 * DAY)
        locked = self.aged(self.seat(self.repo, "user-locked"), 2 * DAY)
        moved = self.aged(self.seat(self.repo, "moved"), 2 * DAY)
        uncertain = self.aged(self.seat(self.repo, "uncertain"), 2 * DAY)
        victim = self.seat(self.repo, "victim")
        forged = self.seat(self.repo, "forged")
        (forged / "tracked").write_text((victim / "tracked").read_text())
        (forged / ".git").write_text(f"gitdir: {self.repo / '.git/worktrees/victim'}\n")
        self.aged(forged, 2 * DAY)
        admins = self.repo / ".git/worktrees"
        remove, lstat, stale = gc._remove_observed, os.lstat, False

        def during_remove(path, observed, **kw):
            nonlocal stale
            done = remove(path, observed, **kw)
            if path == returned:
                returned.mkdir()
                (returned / "ignored.txt").write_text("keep ignored\n")
            elif path == locked:
                (admins / "user-locked/locked").write_text("keep me\n")
            elif path == moved:
                (admins / "moved/gitdir").write_text(str(self.root / "elsewhere/.git") + "\n")
            elif path == uncertain:
                stale = True
            return done

        def uncertain_lstat(path, *args, **kw):
            if stale and path == uncertain:
                raise OSError(errno.ESTALE, "stale", str(path))
            return lstat(path, *args, **kw)

        with (patch.object(gc, "_remove_observed", during_remove),
              patch.object(os, "lstat", uncertain_lstat)):
            gc.gc(lambda _: None)
        self.assertEqual((returned / "ignored.txt").read_text(), "keep ignored\n")
        self.assertTrue((admins / "returned/index").is_file())
        self.assertFalse(locked.exists())
        self.assertEqual((admins / "user-locked/locked").read_text(), "keep me\n")
        self.assertFalse(moved.exists())
        self.assertTrue((admins / "moved/index").is_file())
        self.assertFalse(uncertain.exists())
        self.assertTrue((admins / "uncertain/index").is_file())
        self.assertFalse(forged.exists())
        self.assertTrue((admins / "victim/index").is_file())
        self.assertIn(f"worktree {victim}\n", self.listed(self.repo))

    def test_lstat_error_at_pre_removal_gate_refuses_before_git(self):
        self._declare_cleanup()
        self_proc = [Path("/proc") / str(os.getpid())]
        then = time.time() - 35 * DAY
        cleanup, take, lstat, git_out = (worktrees._run_cleanup_line, worktrees._take_checkout,
                                         Path.lstat, run.git_out)
        for collect in (gc.gc, gc.sweep):
            with self.subTest(collect=collect.__name__):
                directory, wt, branch = self.receipt(
                    f"estale-{collect.__name__}", self.repo, started_at=then, finished_at=then)
                errors, attempts = [], []
                with ExitStack() as held:
                    opened = []

                    def during(*args, **kw):
                        opened.append(held.enter_context((directory / "result.md").open("a")))
                        return cleanup(*args, **kw)

                    def transient(path):
                        if path == wt and not errors:
                            errors.append(path)
                            raise OSError(errno.ESTALE, "Stale file handle", str(wt))
                        return lstat(path)

                    def attempt(*args, **kw):
                        if args[1] != wt:
                            return take(*args, **kw)
                        with patch.object(Path, "lstat", transient):
                            return take(*args, **kw)

                    def track(repo, *args, **kw):
                        if args[:2] == ("worktree", "remove") and args[-1] == str(wt):
                            attempts.append(args[-1])
                        return git_out(repo, *args, **kw)

                    with (patch.object(retention, "process_dirs", return_value=self_proc),
                          patch.object(worktrees, "_run_cleanup_line", during),
                          patch.object(worktrees.worker, "kill_marked"),
                          patch.object(worktrees, "_take_checkout", attempt),
                          patch.object(run, "git_out", track)):
                        collect(lambda _: None)
                    self.assertEqual(errors, [wt])
                    self.assertEqual(attempts, [])
                    self.assertTrue(wt.is_dir() and self.branch_exists(self.repo, branch)
                                    and (directory / "run.json").is_file())
                    opened[0].write("edit")
                    opened[0].flush()
                    self.assertGreater(os.fstat(opened[0].fileno()).st_nlink, 0)

    def test_collector_rechecks_before_fallback_and_refuses_for_the_pass(self):
        old = time.time() - 35 * DAY
        directory, wt, branch = self.receipt("old", self.repo, started_at=old, finished_at=old)
        shutil.rmtree(self.repo / ".git/worktrees" / wt.name)
        git_out = run.git_out

        def during_git(repo, *args, **kw):
            result = git_out(repo, *args, **kw)
            if args[:2] == ("worktree", "remove") and args[-1] == str(wt):
                held.callback(os.close, os.open(wt, os.O_RDONLY | os.O_DIRECTORY))
            return result

        with (patch.object(retention, "process_dirs", return_value=[Path("/proc") / str(os.getpid())]),
              worktrees.removal_pass() as refused):
            with ExitStack() as held, patch.object(run, "git_out", during_git):
                self.assertEqual(gc.gc(lambda _: None), [])
            self.assertIn(wt, refused)
            self.assertIn(directory, refused)
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertTrue((wt / "tracked").is_file())
        self.assertTrue(self.branch_exists(self.repo, branch))
        self.assertTrue((directory / "run.json").is_file())
        self.assertIn(str(directory), gc.gc(lambda _: None))

    def test_final_fallback_refusal_keeps_expiring_record_and_orphan(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        self_proc = [Path("/proc") / str(os.getpid())]
        old = time.time() - 35 * DAY
        directory, wt, _ = self.receipt("old", self.repo, started_at=old, finished_at=old)
        locked = self.partial_checkout(wt, "node_modules")
        pointer = (wt / ".git").read_bytes()
        admin = self.repo / ".git/worktrees/old"
        saved = shutil.copytree(admin, self.root / "registration")
        scratch_dir, work = self.scratch("old-scratch", 35 * DAY)
        scratch_locked = self.locked_tree(work)
        orphan = config.WT / "old-orphan"
        orphan_locked = self.locked_tree(orphan)
        self.aged(orphan, 2 * DAY)

        git_out, rmtree, clear = run.git_out, shutil.rmtree, gc.clear_tree
        opened = []

        def during_git(repo, *args, **kw):
            result = git_out(repo, *args, **kw)
            if args[:2] == ("worktree", "remove") and args[-1] == str(wt):
                opened.append(held.enter_context((locked / "layer").open("a")))
            return result

        def during_scratch_rmtree(path, *args, **kw):
            try:
                return rmtree(path, *args, **kw)
            except OSError:
                if Path(path) == work:
                    held.enter_context((scratch_locked / "layer").open("a"))
                raise

        orphan_seen = False

        def during_orphan_clear(tree, report, **kw):
            nonlocal orphan_seen
            result = clear(tree, report, **kw)
            if tree == orphan and not orphan_seen:
                orphan_seen = True
                held.enter_context((orphan_locked / "layer").open("a"))
            return result

        with (patch.object(retention, "process_dirs", return_value=self_proc),
              worktrees.removal_pass() as refused):
            with (ExitStack() as held,
                  patch.object(run, "git_out", during_git),
                  patch.object(shutil, "rmtree", during_scratch_rmtree),
                  patch.object(gc, "clear_tree", during_orphan_clear)):
                self.assertEqual(gc.gc(lambda _: None), [])
                self.assertEqual(len(opened), 1)
                state = run_record.read_state(scratch_dir)
                self.assertIsNone(gc.drop_tree(state, work, lambda _: None, with_run=True))
            self.assertTrue({wt, directory, work, scratch_dir, orphan} <= refused)
            self.assertEqual(gc.leftovers(), {})
            self.assertEqual(gc.gc(lambda _: None), [])
        for record_dir in (directory, scratch_dir):
            self.assertTrue((record_dir / "run.json").is_file())
        self.assertTrue((orphan_locked / "layer").exists())
        # Restore the registration and tracked file so Git can retry. A stale pointer alone
        # cannot establish that the remaining output is disposable.
        shutil.copytree(saved, admin, dirs_exist_ok=True)
        (wt / ".git").write_bytes(pointer)
        (wt / "tracked").write_text("base\n")
        removed = gc.gc(lambda _: None)
        self.assertCountEqual(removed, [str(directory), str(scratch_dir)])
        for tree in (wt, work, orphan):
            self.assertIn(str(tree), gc.leftovers())

    def rmdir_path(self, path, *, dir_fd=None):
        return Path(path) if dir_fd is None else Path(os.readlink(f"/proc/self/fd/{dir_fd}")) / path

    def disposable_build(self, wt, automatic):
        # Reach partial removal in both modes. Only manual GC accepts ignored output.
        if automatic:
            self.git(wt, "add", "-f", "build")
            self.git(wt, "commit", "-qm", "build")

    def test_partial_orphan_removal_reports_once_and_keeps_new_saves(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        (self.repo / ".git" / "info" / "exclude").write_text("build/\n")
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                tag = "auto" if automatic else "manual"
                idle, saved, cut = [self.seat(self.repo, f"{tag}-{name}")
                                    for name in ("idle", "saved", "cut")]
                # A read-only root keeps .git but loses the contents of src.
                for wt in (idle, saved):
                    (wt / "src").mkdir()
                    (wt / "src" / "note").write_text("original")
                    self.git(wt, "add", "src/note")
                    self.git(wt, "commit", "-qm", "note")
                    self.aged(wt, 2 * DAY)
                    wt.chmod(0o555)
                    self.addCleanup(wt.chmod, 0o755)
                self.locked_tree(cut)
                self.disposable_build(cut, automatic)
                self.aged(cut, 2 * DAY)
                remove = gc._remove_observed
                saves = {saved: saved / "src" / "note", cut: cut / "tracked"}

                def save_after_removal(path, observed, **kw):
                    remove(path, observed, **kw)
                    if note := saves.pop(path, None):
                        self.assertFalse(note.exists())
                        note.write_text("rescued draft")

                logs = []
                with patch.object(gc, "_remove_observed", save_after_removal):
                    self.assertEqual(gc.gc(logs.append, automatic=automatic), [])
                self.assertFalse((idle / "src" / "note").exists())
                self.assertFalse((cut / ".git").exists())
                for note in (saved / "src" / "note", cut / "tracked"):
                    self.assertEqual(note.read_text(), "rescued draft")
                for wt in (idle, saved, cut):
                    self.assertIn(str(wt), gc.leftovers())
                    self.assertEqual(sum(f"gc: left {wt}:" in line for line in logs), 1)
                    self.assertFalse(any(f"sudo rm -rf {wt}" in line for line in logs))

    def test_open_draft_after_partial_orphan_loses_git_survives_later_manual_gc(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        (self.repo / ".git" / "info" / "exclude").write_text("build/\n")
        for automatic in (False, True):
            tag = "auto" if automatic else "manual"
            with self.subTest(automatic=automatic):
                resave = self.seat(self.repo, f"{tag}-resave")
                self.locked_tree(resave)
                self.disposable_build(resave, automatic)
                self.aged(resave, 2 * DAY)
                # Still has .git after partial removal: busy refusal defers leftover recording
                # so an idle locked checkout retries on the next pass.
                locked = self.seat(self.repo, f"{tag}-locked")
                self.locked_tree(locked)
                self.disposable_build(locked, automatic)
                self.aged(locked, 2 * DAY)
                locked.chmod(0o555)
                self.addCleanup(locked.chmod, 0o755)
                # Unrelated idle plain directory without .git still cleans up manually.
                plain = config.WT / f"{tag}-plain"
                plain.mkdir()
                (plain / "note").write_text("abandoned")
                self.aged(plain, 2 * DAY)

                draft, remove = resave / "tracked", gc._remove_observed
                calls, opened, logs = [], {}, []
                with worktrees.removal_pass() as refused:
                    with ExitStack() as open_files:
                        def during_remove(path, observed, **kw):
                            calls.append(path)
                            remove(path, observed, **kw)
                            if path == resave and resave.exists() and resave not in opened:
                                stream = open_files.enter_context(draft.open("w"))
                                stream.write("new draft")
                                stream.flush()
                                opened[resave] = stream
                            elif path == locked and locked.exists() and locked not in opened:
                                opened[locked] = open_files.enter_context((locked / "tracked").open())

                        with patch.object(gc, "_remove_observed", during_remove):
                            removed = gc.gc(logs.append, automatic=automatic)
                        self.assertEqual(removed, [] if automatic else [str(plain)])
                        self.assertEqual((calls.count(resave), calls.count(locked)), (1, 1))
                        self.assertFalse((resave / ".git").exists())
                        self.assertTrue((locked / ".git").exists())
                        self.assertTrue({resave, locked} <= refused)
                        self.assertIn(str(resave), gc.leftovers())
                        self.assertNotIn(str(locked), gc.leftovers())
                        self.assertEqual(sum(f"gc: left {resave}:" in line for line in logs), 1)
                        self.assertFalse(any(f"sudo rm -rf {resave}" in line for line in logs))
                        self.assertGreater(os.fstat(opened[resave].fileno()).st_nlink, 0)
                        self.assertTrue(os.path.samefile(draft, opened[resave].fileno()))
                    # Refusal holds through this pass even after the handles close.
                    with patch.object(gc, "_remove_observed", during_remove):
                        self.assertEqual(gc.gc(logs.append, automatic=automatic), [])
                    self.assertEqual((calls.count(resave), calls.count(locked)), (1, 1))
                # Later manual sweep keeps the saved draft, removes any leftover plain dir,
                # and retries the now-idle locked checkout that still had .git.
                later_logs = []
                with (patch.object(time, "time", return_value=time.time() + 3 * DAY),
                      patch.object(gc, "_remove_observed", wraps=remove) as later_remove):
                    later = gc.gc(later_logs.append)
                self.assertEqual(draft.read_text(), "new draft")
                self.assertFalse(plain.exists())
                self.assertEqual(later, [str(plain)] if automatic else [])
                self.assertNotIn(resave, [call.args[0] for call in later_remove.call_args_list])
                self.assertIn(str(locked), gc.leftovers())
                self.assertFalse(any(f"gc: left {resave}:" in line for line in later_logs))
                self.assertEqual(sum(f"gc: left {locked}:" in line for line in later_logs), 1)

        # A writer opening during unremovable()'s permission check on a temporarily read-only
        # checkout with .git intact is refused for the pass, not permanently recorded.
        temporary = self.aged(self.seat(self.repo, "temporary-ro"), 2 * DAY)
        temporary.chmod(0o555)
        self.addCleanup(lambda: temporary.exists() and temporary.chmod(0o755))
        access, handles = os.access, []
        with worktrees.removal_pass() as refused:
            with ExitStack() as open_files:
                def check_access(path, mode, *args, **kw):
                    if path == temporary and mode == (os.R_OK | os.W_OK | os.X_OK) and not handles:
                        handles.append(open_files.enter_context((temporary / "tracked").open("a")))
                    return access(path, mode, *args, **kw)

                with patch.object(os, "access", check_access):
                    gc.gc(lambda _: None)
                self.assertEqual(len(handles), 1)
                self.assertTrue((temporary / ".git").exists())
                self.assertIn(temporary, refused)
                self.assertNotIn(str(temporary), gc.leftovers())
        temporary.chmod(0o755)
        with patch.object(time, "time", return_value=time.time() + 3 * DAY):
            gc.gc(lambda _: None)
        self.assertFalse(temporary.exists())

        # Access changing in either direction across the activity scan still preserves
        # drafts saved after partial removal took .git.
        rmdir = os.rmdir
        for mode in ("restore", "restrict-open", "restrict-closed"):
            with self.subTest(access=mode):
                wt = self.seat(self.repo, f"temp-{mode}")
                if mode != "restore":
                    (wt / "build").mkdir()
                    (wt / "build" / "out").touch()
                self.aged(wt, 2 * DAY)
                self.addCleanup(lambda p=wt: p.exists() and p.chmod(0o755))
                draft, saved, flipped = wt / "tracked", [], []
                with worktrees.removal_pass() as refused:
                    with ExitStack() as open_files:
                        def on_rmdir(path, *args, **kw):
                            target = self.rmdir_path(path, **kw)
                            if target == wt and not saved:
                                self.assertFalse((wt / ".git").exists())
                                stream = open_files.enter_context(draft.open("w"))
                                stream.write("saved draft")
                                stream.flush()
                                saved.append(stream)
                                if mode == "restore":
                                    wt.chmod(0)
                                elif mode == "restrict-closed":
                                    stream.close()
                            return rmdir(path, *args, **kw)

                        def flip_during_scan():
                            if saved and not flipped:
                                wt.chmod(0o755 if mode == "restore" else 0)
                                flipped.append(wt)
                            return [Path("/proc") / str(os.getpid())]

                        with (patch.object(os, "rmdir", on_rmdir),
                              patch.object(retention, "process_dirs", flip_during_scan)):
                            gc.gc(lambda _: None)
                        wt.chmod(0o755)
                        self.assertTrue(flipped)
                        self.assertEqual(wt in refused, mode != "restrict-closed")
                        self.assertIn(str(wt), gc.leftovers())
                with patch.object(time, "time", return_value=time.time() + 3 * DAY):
                    gc.gc(lambda _: None)
                self.assertEqual(draft.read_text(), "saved draft")

        # If .git disappears during the activity scan, rechecking still records the draft.
        for opened in (True, False):
            with self.subTest(vanish_git_open=opened):
                wt = self.seat(self.repo, f"vanish-git-{opened}")
                if opened:
                    self.locked_tree(wt)
                    wt.chmod(0o555)
                self.aged(wt, 2 * DAY)
                self.addCleanup(lambda p=wt: p.exists() and p.chmod(0o755))
                draft, started, saved = wt / "tracked", [], []
                with worktrees.removal_pass() as refused:
                    with ExitStack() as open_files:
                        def on_remove(path, observed, **kw):
                            if path == wt and not started:
                                started.append(wt)
                                if not opened:
                                    return
                            return remove(path, observed, **kw)

                        def take_git_during_scan():
                            if started and not saved:
                                self.assertTrue((wt / ".git").exists())
                                wt.chmod(0o755)
                                (wt / ".git").unlink()
                                stream = open_files.enter_context(draft.open("w"))
                                stream.write("saved after scan")
                                stream.flush()
                                saved.append(stream)
                                if not opened:
                                    stream.close()
                            return [Path("/proc") / str(os.getpid())]

                        with (patch.object(gc, "_remove_observed", on_remove),
                              patch.object(retention, "process_dirs", take_git_during_scan)):
                            gc.gc(lambda _: None)
                        self.assertTrue(saved)
                        self.assertEqual(wt in refused, opened)
                        self.assertIn(str(wt), gc.leftovers())
                with patch.object(time, "time", return_value=time.time() + 3 * DAY):
                    gc.gc(lambda _: None)
                self.assertEqual(draft.read_text(), "saved after scan")

    def test_late_build_output_stops_orphan_removal_before_git_is_lost(self):
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        (self.repo / ".git/info/exclude").write_text("build/\n")
        rmdir = os.rmdir
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                wt = self.seat(self.repo, "auto-build" if automatic else "manual-build")
                output = wt / "build" / "out"
                output.parent.mkdir()
                output.touch()
                self.disposable_build(wt, automatic)
                self.aged(wt, 2 * DAY)

                def finish_build(path, *args, **kw):
                    if self.rmdir_path(path, **kw) == output.parent:
                        self.assertFalse(output.exists())
                        output.write_text("late output")
                    return rmdir(path, *args, **kw)

                with patch.object(os, "rmdir", finish_build):
                    gc.gc(lambda _: None, automatic=automatic)
                self.assertEqual(output.read_text(), "late output")
                self.assertTrue((wt / ".git").is_file())

    def test_writable_orphan_losing_git_during_partial_removal_keeps_drafts(self):
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        (self.repo / ".git" / "info" / "exclude").write_text("build/\n")
        rmdir, remove = os.rmdir, gc._remove_observed
        for automatic in (False, True):
            tag = "auto" if automatic else "manual"
            with self.subTest(automatic=automatic):
                open_wt = self.seat(self.repo, f"{tag}-open")
                closed_wt = self.seat(self.repo, f"{tag}-closed")
                intact_wt = self.seat(self.repo, f"{tag}-intact")
                for wt in (open_wt, closed_wt):
                    (wt / "build").mkdir()
                    (wt / "build" / "out").touch()
                    self.disposable_build(wt, automatic)
                for wt in (open_wt, closed_wt, intact_wt):
                    self.aged(wt, 2 * DAY)

                saved, opened, logs = set(), {}, []
                with worktrees.removal_pass() as refused:
                    with ExitStack() as open_files:
                        def concurrent_rmdir(path, *args, **kw):
                            target = self.rmdir_path(path, **kw)
                            # The draft itself keeps the root nonempty. Writing earlier
                            # into build/ would stop cleanup before it takes .git.
                            if target == open_wt and target not in saved:
                                self.assertFalse((target / ".git").exists())
                                stream = open_files.enter_context((target / "tracked").open("w"))
                                stream.write("saved draft")
                                stream.flush()
                                opened[target] = stream
                                saved.add(target)
                            elif target == closed_wt and target not in saved:
                                self.assertFalse((target / ".git").exists())
                                (target / "tracked").write_text("closed draft")
                                saved.add(target)
                            return rmdir(path, *args, **kw)

                        def partial_remove(path, observed, **kw):
                            if path == intact_wt and intact_wt not in opened:
                                opened[intact_wt] = open_files.enter_context(
                                    (intact_wt / "tracked").open())
                                return
                            return remove(path, observed, **kw)

                        with (patch.object(os, "rmdir", concurrent_rmdir),
                              patch.object(gc, "_remove_observed", partial_remove)):
                            self.assertEqual(gc.gc(logs.append, automatic=automatic), [])
                        self.assertEqual(saved, {open_wt, closed_wt})
                        self.assertTrue({open_wt, intact_wt} <= refused)
                        self.assertNotIn(closed_wt, refused)
                        self.assertTrue({str(open_wt), str(closed_wt)} <= set(gc.leftovers()))
                        self.assertNotIn(str(intact_wt), gc.leftovers())
                        for wt in (open_wt, closed_wt):
                            self.assertEqual(sum(f"gc: left {wt}:" in line for line in logs), 1)
                        self.assertFalse(any(f"gc: left {intact_wt}:" in line for line in logs))
                with patch.object(time, "time", return_value=time.time() + 3 * DAY):
                    later = gc.gc(lambda _: None)
                self.assertEqual((open_wt / "tracked").read_text(), "saved draft")
                self.assertEqual((closed_wt / "tracked").read_text(), "closed draft")
                self.assertFalse(intact_wt.exists())
                self.assertEqual(later, [str(intact_wt)])

    def test_full_disk_defers_orphans_without_losing_saved_drafts(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        (self.repo / ".git/info/exclude").write_text("build/\n")
        ledger = config.STATE / "gc-leftovers.json"
        previous = config.WT / "previous"
        previous.mkdir()
        (previous / "draft").write_text("earlier work")
        self.aged(previous, 2 * DAY)
        stamp = time.time()
        config._write_json(ledger, {str(previous): stamp})
        write, remove = config._write_json, gc._remove_observed
        for automatic in (False, True):
            # Fail when reserving the draft, reserving the idle tree, or retiring it.
            for capacity in (0, 1, 2):
                with self.subTest(automatic=automatic, capacity=capacity):
                    tag = f"{automatic}-{capacity}"
                    wt = self.seat(self.repo, f"{tag}-draft")
                    self.locked_tree(wt)
                    self.disposable_build(wt, automatic)
                    self.aged(wt, 2 * DAY)
                    idle = self.aged(self.seat(self.repo, f"{tag}-idle"), 2 * DAY)
                    draft = wt / "tracked"
                    writes, writers = [], []

                    def full(path, data, **kw):
                        if path == ledger:
                            writes.append(data)
                            if len(writes) > capacity:
                                raise OSError(errno.ENOSPC, "no space left")
                        write(path, data, **kw)

                    def save(path, observed, **kw):
                        if path == wt:
                            self.assertIn(str(wt), gc.leftovers())
                        removed = remove(path, observed, **kw)
                        if path == wt:
                            stream = open_files.enter_context(draft.open("w"))
                            stream.write("new draft")
                            stream.flush()
                            writers.append(stream)
                        return removed

                    with (ExitStack() as open_files, patch.object(config, "_write_json", full),
                          patch.object(gc, "_remove_observed", save)):
                        gc.gc(lambda _: None, automatic=automatic)
                        self.assertGreater(len(writes), capacity)
                        if capacity == 2:
                            self.assertFalse(idle.exists())
                            self.assertIn(str(idle), gc.leftovers())
                        else:
                            self.assertTrue((idle / ".git").exists())
                        if capacity:
                            self.assertTrue(writers)
                            self.assertFalse((wt / ".git").exists())
                            self.assertIn(str(wt), gc.leftovers())
                        else:
                            self.assertTrue((wt / ".git").exists())
                            self.assertEqual(draft.read_text(), wt.name + "\n")
                            draft.write_text("new draft")
                    with patch.object(time, "time", return_value=time.time() + 3 * DAY):
                        gc.gc(lambda _: None)
                    self.assertEqual(gc.leftovers()[str(previous)], stamp)
                    self.assertEqual((previous / "draft").read_text(), "earlier work")
                    self.assertEqual(draft.read_text(), "new draft")
                    self.assertFalse(idle.exists())
                    self.assertNotIn(str(idle), gc.leftovers())
                    if capacity == 2:
                        self.git(self.repo, "worktree", "add", "-q", str(idle), f"seat/{idle.name}")
                        self.aged(idle, 2 * DAY)
                        gc.gc(lambda _: None)
                        self.assertFalse(idle.exists())

    def test_leftover_update_preserves_prior_entries_and_inconclusive_git_checks(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        (self.repo / ".git" / "info" / "exclude").write_text("build/\n")
        ledger = config.STATE / "gc-leftovers.json"
        remove, read_bytes = gc._remove_observed, retention.read_bytes
        lstat, path_lstat = os.lstat, Path.lstat

        # Errors reserving protection or inspecting the remains preserve both drafts.
        for failure in ("read", "chmod-open", "chmod-closed", "lstat", "git-lstat", "safe-lstat",
                        "inaccessible"):
            with self.subTest(failure=failure):
                previous = config.WT / f"previous-{failure}"
                self.locked_tree(previous)
                prev_draft = previous / "draft"
                prev_draft.write_text("previous work")
                config._write_json(ledger, {str(previous): time.time()})
                wt = self.seat(self.repo, f"resave-{failure}")
                self.locked_tree(wt)
                self.aged(wt, 2 * DAY)
                writers, loaded, errors = [], [], []

                def save(path, observed, **kw):
                    remove(path, observed, **kw)
                    if path == wt and wt.exists() and not writers:
                        if failure in ("chmod-closed", "safe-lstat"):
                            (wt / "tracked").write_text("second draft")
                            writers.append(wt / "tracked")
                        else:
                            stream = open_files.enter_context((wt / "tracked").open("w"))
                            stream.write("second draft")
                            stream.flush()
                            writers.append(stream)
                        if failure.startswith("chmod-"):
                            ledger.chmod(0o000)
                        if failure == "inaccessible":
                            wt.chmod(0)
                            open_files.callback(wt.chmod, 0o755)

                def failing_read(path):
                    if failure == "read" and path == ledger and loaded and not errors:
                        errors.append(path)
                        raise OSError(errno.EIO, "temporary read error")
                    data = read_bytes(path)
                    if path == ledger:
                        loaded.append(path)
                    return data

                def failing_stat(fn, target, ready):
                    def wrapped(path, *args, **kw):
                        if path == target and ready() and not errors:
                            errors.append(path)
                            raise OSError(errno.EIO, "temporary stat error")
                        return fn(path, *args, **kw)
                    return wrapped

                with ExitStack() as open_files:
                    os_stat = (failing_stat(lstat, wt / ".git" if failure == "git-lstat" else previous,
                                            lambda: writers if failure == "git-lstat" else loaded)
                               if failure in ("lstat", "git-lstat") else lstat)
                    p_stat = (failing_stat(path_lstat, ledger, lambda: loaded)
                              if failure == "safe-lstat" else path_lstat)
                    with (patch.object(gc, "_remove_observed", save),
                          patch.object(retention, "read_bytes", failing_read),
                          patch.object(os, "lstat", os_stat),
                          patch.object(Path, "lstat", p_stat)):
                        gc.gc(lambda _: None)
                    self.assertEqual(len(writers), 1)
                    self.assertEqual(bool(errors), failure in ("read", "lstat", "git-lstat", "safe-lstat"))
                self.assertFalse((wt / ".git").exists())
                if ledger.exists():
                    ledger.chmod(0o600)
                self.assertTrue({str(previous), str(wt)} <= set(gc.leftovers()))
                with patch.object(time, "time", return_value=time.time() + 3 * DAY):
                    gc.gc(lambda _: None)
                self.assertEqual(prev_draft.read_text(), "previous work")
                self.assertEqual((wt / "tracked").read_text(), "second draft")

        # Sweep reads the ledger before its final sandbox check, not after it.
        config._write_json(ledger, {})
        box = config.TMP / "smoke-reused"
        box.mkdir()
        self.aged(box, 2 * DAY)
        reads = []

        def claim_on_third_read(path):
            data = read_bytes(path)
            if path == ledger and box.exists():
                reads.append(path)
                if len(reads) == 3:
                    self.assertTrue(retention.begin(box, "smoke"))
                    (box / "progress").write_text("active run")
            return data

        with patch.object(retention, "read_bytes", claim_on_third_read):
            gc.sweep(lambda _: None)
        self.assertEqual(len(reads), 3)
        self.assertEqual((box / "progress").read_text(), "active run")

        # Losing search permission on a read-only checkout makes .git lookup inconclusive;
        # keep the pass refusal without permanently adding the registered checkout to leftovers.
        locked = self.aged(self.seat(self.repo, "temporarily-unsearchable"), 2 * DAY)
        locked.chmod(0o555)
        self.addCleanup(lambda: locked.exists() and locked.chmod(0o755))
        clear, opened = gc.clear_tree, []
        with worktrees.removal_pass() as refused, ExitStack() as open_files:
            def during_clear(tree, *args, **kw):
                result = clear(tree, *args, **kw)
                if tree == locked and result:
                    opened.append(open_files.enter_context((locked / "tracked").open("a")))
                    locked.chmod(0o444)
                return result

            with patch.object(gc, "clear_tree", during_clear):
                gc.gc(lambda _: None)
            self.assertEqual(len(opened), 1)
            self.assertIn(locked, refused)
            self.assertNotIn(str(locked), gc.leftovers())
            locked.chmod(0o755)
        self.assertTrue((locked / ".git").is_file())
        with patch.object(time, "time", return_value=time.time() + 3 * DAY):
            gc.gc(lambda _: None)
        self.assertFalse(locked.exists())

    def test_preview_skips_stale_worktrees_when_leftovers_cannot_be_read(self):
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        kept = self.aged(self.seat(self.repo, "kept"), 2 * DAY)
        clean = self.aged(self.seat(self.repo, "clean"), 2 * DAY)
        draft_wt = config.WT / "left-draft"
        draft_wt.mkdir()
        draft = draft_wt / "draft"
        draft.write_text("unique")
        self.aged(draft_wt, 2 * DAY)
        _, unmerged_wt, _ = self.receipt("unmerged", self.other, merged=False, no_merge=True,
                                         finished_at=time.time() - 8 * DAY)
        box = self.sandbox("smoke-independent", age=2 * DAY)
        ledger = config.STATE / "gc-leftovers.json"
        self.assertFalse(ledger.exists())
        for flags in (["--dry-run"], ["--dry-run", "--automatic"]):
            preview = self.gc(*flags)
            box_kind = "smoke" if "--automatic" in flags else "smoke-sandbox"
            self.assertIn(f"gc: would remove orphan-worktree {clean}", preview)
            self.assertIn(f"gc: would remove unmerged-worktree {unmerged_wt}", preview)
            self.assertIn(f"gc: would remove {box_kind} {box}", preview)
        ledger.parent.mkdir(parents=True, exist_ok=True)
        config._write_json(ledger, {str(kept): time.time(), str(draft_wt): time.time()})
        before = ledger.read_bytes()

        backup = self.root / "leftovers-backup"
        os.link(ledger, backup)
        for flags in (["--dry-run"], ["--dry-run", "--automatic"]):
            preview = self.gc(*flags)
            box_kind = "smoke" if "--automatic" in flags else "smoke-sandbox"
            self.assertNotIn("would remove orphan-worktree", preview)
            self.assertNotIn("would remove unmerged-worktree", preview)
            self.assertIn(f"gc: would remove {box_kind} {box}", preview)
        self.assertEqual(backup.read_bytes(), before)
        backup.unlink()

        read = retention.read_bytes
        def unavailable(path):
            if path == ledger:
                raise OSError("collector state temporarily unavailable")
            return read(path)

        stale_plan = [item for item in gc.gc_plan()
                      if item["kind"] in ("orphan-worktree", "unmerged-worktree")]
        self.assertEqual({item["path"] for item in stale_plan}, {str(clean), str(unmerged_wt)})
        with patch.object(retention, "read_bytes", unavailable):
            for flags in (["--dry-run"], ["--dry-run", "--automatic"]):
                preview = self.gc(*flags)
                box_kind = "smoke" if "--automatic" in flags else "smoke-sandbox"
                self.assertNotIn("would remove orphan-worktree", preview)
                self.assertNotIn("would remove unmerged-worktree", preview)
                self.assertIn(f"gc: would remove {box_kind} {box}", preview)
            with patch.object(gc, "gc_candidates", return_value=iter(stale_plan)):
                self.assertEqual(gc.gc(lambda _: None), [])
            removed = gc.gc(lambda _: None)
        self.assertEqual(removed, [str(box)])
        self.assertEqual(draft.read_text(), "unique")
        for path in (kept, clean, draft_wt, unmerged_wt):
            self.assertTrue(path.is_dir(), path)
        self.assertEqual(ledger.read_bytes(), before)

        for flags in (["--dry-run"], ["--dry-run", "--automatic"]):
            preview = self.gc(*flags)
            self.assertIn(f"gc: would remove orphan-worktree {clean}", preview)
            self.assertIn(f"gc: would remove unmerged-worktree {unmerged_wt}", preview)
            self.assertNotIn(str(kept), preview)
            self.assertNotIn(str(draft_wt), preview)
        self.assertEqual(ledger.read_bytes(), before)
        self.assertEqual(set(gc.leftovers()), {str(kept), str(draft_wt)})

        # A missed lookup at the final check must not replace the ledger with an empty one.
        for module, name in ((os, "lstat"), (retention, "read_bytes")):
            lookup = getattr(module, name)
            missed = []

            def missing_once(path, *args, **kw):
                if path == ledger and not missed:
                    missed.append(path)
                    raise FileNotFoundError(errno.ENOENT, "temporary lookup failure")
                return lookup(path, *args, **kw)

            idle = self.aged(self.seat(self.repo, f"idle-{name}"), 2 * DAY)
            plan = [item for item in gc.gc_plan() if item["path"] == str(idle)]
            with (patch.object(gc, "gc_candidates", return_value=plan),
                  patch.object(module, name, missing_once)):
                self.assertEqual(gc.gc(lambda _: None), [str(idle)])
            self.assertEqual(missed, [ledger])
            self.assertEqual(ledger.read_bytes(), before)

    def test_automatic_orphan_cleanup_keeps_ignored_work_without_a_run_record(self):
        (self.repo / ".git" / "info" / "exclude").write_text("private/\n")
        idle = self.aged(self.seat(self.repo, "clean"), 2 * DAY)
        saved = self.seat(self.repo, "saved")
        draft = saved / "private" / "records.csv"
        draft.parent.mkdir()
        draft.write_text("draft")
        self.aged(saved, 2 * DAY)

        removal = f"gc: would remove orphan-worktree {saved}"
        self.assertIn(removal, self.gc("--dry-run"))
        preview = self.gc("--dry-run", "--automatic")
        self.assertNotIn(removal, preview)
        self.assertIn(f"gc: would remove orphan-worktree {idle}", preview)
        for _ in range(2):
            gc.gc(lambda _: None, automatic=True)
            self.assertEqual(draft.read_text(), "draft")
            self.assertTrue((saved / ".git").is_file())
            self.assertFalse(idle.exists())

    def test_orphan_removes_ignored_links_and_empty_folders_but_keeps_an_edit_to_a_link(self):
        (self.repo / ".git" / "info" / "exclude").write_text("build/\n")
        idle, edited = (self.seat(self.repo, name) for name in ("idle", "edited"))
        for wt in (idle, edited):
            build = wt / "build"
            build.mkdir()
            (build / "a").write_text("cache")
            os.utime(build / "a", (1000, 1000))
            os.link(build / "a", build / "b")
            self.aged(wt, 2 * DAY)
        empty = idle / "build" / "empty"
        empty.mkdir()
        empty.chmod(0o400)
        self.addCleanup(lambda: empty.exists() and empty.chmod(0o700))
        unlink, saved = os.unlink, []

        def save_between_links(name, *, dir_fd=None):
            unlink(name, dir_fd=dir_fd)
            if name in ("a", "b") and not saved and os.path.samefile(dir_fd, edited / "build"):
                draft = edited / "build" / ("b" if name == "a" else "a")
                draft.write_text("draft")
                saved.append(draft)

        with patch.object(os, "unlink", save_between_links), worktrees.removal_pass() as refused:
            self.assertEqual(gc.gc(lambda _: None), [str(idle)])
            self.assertIn(edited, refused)
        self.assertFalse(idle.exists())
        self.assertEqual(saved[0].read_text(), "draft")
        self.assertTrue((edited / ".git").exists())
        self.assertEqual(gc.leftovers(), {})

    def test_orphan_saves_during_listing_and_after_final_checks_survive(self):
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc/self").resolve()]))
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        scan, remove = os.scandir, gc._remove_observed
        for automatic in (False, True):
            with self.subTest(automatic=automatic), worktrees.removal_pass() as refused:
                tag = "auto" if automatic else "manual"
                opened, closed, busy, late, idle = [
                    self.aged(self.seat(self.repo, f"{tag}-{name}"), 2 * DAY)
                    for name in ("open", "closed", "busy", "late", "idle")]
                used = {wt: gc.last_used(wt) for wt in (opened, closed, busy, late)}
                pending = {opened, closed, busy}
                handles = {}

                def during_scan(path="."):
                    listing = scan(path)
                    if not isinstance(path, int):
                        return listing
                    wt = next((w for w in pending if os.path.samefile(path, w)), None)
                    if wt is None:
                        return listing
                    pending.remove(wt)
                    draft = wt / "tracked"
                    if wt == closed:
                        draft.write_text("saved and closed")
                    elif wt == busy:
                        handles[wt] = self.stack.enter_context(draft.open("a"))
                    else:
                        handles[wt] = self.stack.enter_context(draft.open("w"))
                        handles[wt].write("saved while open")
                        handles[wt].flush()
                    return listing

                def after_checks(path, observed, **kw):
                    if path == late:
                        (path / "tracked").write_text("saved after checks")
                    return remove(path, observed, **kw)

                with (patch.object(os, "scandir", during_scan),
                      patch.object(gc, "_remove_observed", after_checks)):
                    self.assertEqual(gc.gc(lambda _: None, automatic=automatic), [str(idle)])
                self.assertFalse(idle.exists())
                self.assertFalse(pending)
                for wt, handle in handles.items():
                    self.assertTrue(os.path.samefile(wt / "tracked", handle.fileno()))
                self.assertEqual((opened / "tracked").read_text(), "saved while open")
                self.assertEqual((closed / "tracked").read_text(), "saved and closed")
                self.assertEqual((late / "tracked").read_text(), "saved after checks")
                self.assertTrue(used.keys() <= refused)
                self.assertEqual({wt: gc.last_used(wt) for wt in used}, used)
                self.assertEqual(gc.leftovers(), {})

    def test_orphan_worktree_stays_if_writer_starts_during_final_git_queries(self):
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        for automatic in (False, True):
            tag = "auto" if automatic else "manual"
            with self.subTest(automatic=automatic):
                status_wt = self.aged(self.seat(self.repo, f"{tag}-status"), 2 * DAY)
                reg_wt = self.aged(self.seat(self.repo, f"{tag}-reg"), 2 * DAY)
                saved_wt = self.aged(self.seat(self.repo, f"{tag}-saved"), 2 * DAY)
                late_wt = self.aged(self.seat(self.repo, f"{tag}-late"), 2 * DAY)
                # The idle checkout's git prune must not see an inaccessible sibling.
                hidden_wt = self.aged(self.seat(self.other, f"{tag}-hidden"), 2 * DAY)
                idle_wt = self.aged(self.seat(self.repo, f"{tag}-idle"), 2 * DAY)
                trees = {status_wt, reg_wt, saved_wt, late_wt, hidden_wt, idle_wt}
                plan = [i for i in gc.gc_plan(automatic=automatic)
                        if Path(i["path"]) in trees]
                self.assertEqual([i["kind"] for i in plan], ["orphan-worktree"] * len(trees))
                git_in, git_dirs, left_behind = orch.git_in, orch.git_dirs, gc.left_behind
                opened, status_seen, fallback_calls = {}, set(), []

                def track_fallback(tree, *args, **kw):
                    fallback_calls.append(Path(tree))
                    return left_behind(tree, *args, **kw)

                with worktrees.removal_pass() as refused:
                    with ExitStack() as open_files:
                        def after_status(path, *args, **kw):
                            result = git_in(path, *args, **kw)
                            if "status" in args:
                                wt = Path(path)
                                if wt == status_wt:
                                    if wt in opened:
                                        # The append reaches disk only after Git returned clean.
                                        opened[wt].close()
                                    else:
                                        opened[wt] = open_files.enter_context((wt / "tracked").open("a"))
                                        opened[wt].write("edit in progress")
                                if wt == late_wt and wt in status_seen:
                                    opened[wt] = open_files.enter_context((wt / "tracked").open("a"))
                                status_seen.add(wt)
                            return result

                        def during_registration(path):
                            if Path(path) == hidden_wt and hidden_wt in status_seen:
                                hidden_wt.chmod(0)
                                open_files.callback(hidden_wt.chmod, 0o755)
                                return None
                            if Path(path) == saved_wt and saved_wt in status_seen:
                                (saved_wt / "tracked").write_text("new draft")
                            if Path(path) == reg_wt and reg_wt in status_seen and reg_wt not in opened:
                                opened[reg_wt] = open_files.enter_context(
                                    (reg_wt / "tracked").open("a"))
                            return git_dirs(path)

                        with (patch.object(gc, "gc_candidates", return_value=plan),
                              patch.object(config, "_write_json", wraps=config._write_json) as write,
                              patch.object(orch, "git_in", after_status),
                              patch.object(orch, "git_dirs", during_registration),
                              patch.object(gc, "left_behind", track_fallback)):
                            removed = gc.gc(lambda _: None, automatic=automatic)
                        self.assertEqual(removed, [str(idle_wt)])
                        # A veto must need no undo write, which could fail on a full disk.
                        for call in write.call_args_list:
                            if call.args[0] == config.STATE / "gc-leftovers.json":
                                self.assertLessEqual(set(call.args[1]), {str(idle_wt)})
                        self.assertFalse(idle_wt.exists())
                        self.assertNotIn(str(idle_wt), self.listed(self.repo))
                        self.assertTrue(self.branch_exists(self.repo, f"seat/{tag}-idle"))
                        for wt in trees - {idle_wt}:
                            self.assertNotIn(wt, fallback_calls)
                            self.assertIn(wt, refused)
                        self.assertEqual(gc.leftovers(), {})
                        for wt in (status_wt, reg_wt, late_wt):
                            self.assertIn(wt, opened)
                            self.assertGreater(os.fstat(opened[wt].fileno()).st_nlink, 0)
                            self.assertTrue(os.path.samefile(wt / "tracked", opened[wt].fileno()))
                            self.assertIn(f"worktree {wt}\n", self.listed(self.repo))
                            self.assertTrue(self.branch_exists(self.repo, f"seat/{wt.name}"))
                        opened[status_wt].write(" and after\n")
                        opened[status_wt].flush()
                    # Refusal holds through this pass even after the clean writer closes its handle.
                    with patch.object(gc, "gc_candidates", return_value=plan):
                        self.assertEqual(gc.gc(lambda _: None, automatic=automatic), [])
                    self.assertTrue(reg_wt.is_dir())
                    self.assertIn(f"worktree {reg_wt}\n", self.listed(self.repo))
                # A later pass removes the now-idle clean checkout and keeps the edited one.
                later = gc.gc(lambda _: None, automatic=automatic)
                self.assertIn(str(reg_wt), later)
                self.assertIn(str(late_wt), later)
                self.assertIn(str(hidden_wt), later)
                self.assertNotIn(str(status_wt), later)
                self.assertNotIn(str(saved_wt), later)
                self.assertIn(f"worktree {saved_wt}\n", self.listed(self.repo))
                self.assertEqual((saved_wt / "tracked").read_text(), "new draft")
                self.assertFalse(reg_wt.exists())
                self.assertNotIn(str(reg_wt), self.listed(self.repo))
                self.assertTrue(self.branch_exists(self.repo, f"seat/{tag}-reg"))
                self.assertIn(f"worktree {status_wt}\n", self.listed(self.repo))
                self.assertTrue((status_wt / "tracked").read_text().endswith("edit in progress and after\n"))

    def test_lost_inventory_after_git_removal_keeps_branch_and_expiring_record(self):
        old = time.time() - 35 * DAY
        directory, wt, branch = self.receipt("old", self.repo, started_at=old, finished_at=old)

        def processes():
            if not wt.exists():
                raise OSError("no proc")
            return []

        with patch.object(retention, "process_dirs", processes):
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertFalse(wt.exists())
        self.assertTrue(self.branch_exists(self.repo, branch))
        self.assertTrue((directory / "run.json").is_file())

    def test_recovery_lock_scan_keeps_extra_foreign_and_unreadable_inventory(self):
        old = time.time() - 9 * DAY
        job = config.JOBS / "acme"
        job.mkdir(parents=True)
        gc.jobs.save_job(job, dict(tasks=[dict(state="passed")], pid=DEAD, finished_at=old))
        logged, logged_wt, _ = self.receipt("archived", self.repo)
        ended, ended_wt, _ = self.receipt("ended", self.repo, state="fail", verdict="FAIL",
                                          merged=False, finished_at=old)
        unmerged, unmerged_wt, _ = self.receipt("unmerged", self.repo, merged=False,
                                                merge_note="PR closed", finished_at=old)
        (config.RUNS / "orphan").mkdir()
        orphan = config.WT / "orphan"
        orphan.mkdir()
        self.aged(orphan, 3 * DAY)
        bare = config.WT / "bare"
        bare.mkdir()
        self.aged(bare, 3 * DAY)
        wanted = {str(job), str(logged / "log.txt"), str(logged_wt),
                  str(ended_wt), str(unmerged_wt), str(orphan), str(bare)}
        plan = [i for i in gc.gc_plan() if i["path"] in wanted]
        locked_plan = [item for item in plan if item["path"] != str(bare)]
        self.assertEqual(len(locked_plan), 6)
        locks = [directory / run_record.RECOVERY_LOCK
                 for directory in (job, logged, ended, unmerged, config.RUNS / "orphan")]
        # Unavailable process information refuses every candidate inside its lock.
        with (patch.object(gc, "gc_candidates", return_value=plan),
              patch.object(retention, "process_dirs", side_effect=OSError("no proc"))):
            self.assertEqual(gc.gc(lambda _: None), [])
        # A second descriptor in this process holding the same lock name keeps each target.
        self_proc = Path("/proc") / str(os.getpid())
        with ExitStack() as held:
            for lock_path in locks:
                held.enter_context(lock_path.open("a"))
            with (patch.object(gc, "gc_candidates", return_value=locked_plan),
                  patch.object(retention, "process_dirs", return_value=[self_proc])):
                self.assertEqual(gc.gc(lambda _: None), [])
        # A different process holding the same lock name keeps each target.
        other = self.root / "proc" / str(DEAD)
        (other / "fd").mkdir(parents=True)
        for index, lock_path in enumerate(locks, start=3):
            (other / "fd" / str(index)).symlink_to(lock_path)
        with (patch.object(gc, "gc_candidates", return_value=locked_plan),
              patch.object(retention, "process_dirs", return_value=[self_proc, other])):
            self.assertEqual(gc.gc(lambda _: None), [])
        # Without those extra holders, this process's own lock is discounted and all go.
        with (patch.object(gc, "gc_candidates", return_value=plan),
              patch.object(retention, "process_dirs", return_value=[self_proc])):
            removed = gc.gc(lambda _: None)
        self.assertCountEqual(removed, [item["path"] for item in plan])
        self.assertFalse((config.RUNS / "bare").exists())

    def scratch(self, name, age, **extra):
        directory, work = config.RUNS / name, config.WORK / name
        directory.mkdir(parents=True)
        work.mkdir(parents=True)
        (work / "crosscheck.md").write_text("the deliverable\n")
        when = time.time() - age
        run_record.save_state(directory, {"run_id": name, "title": name, "state": "pass",
                                          "verdict": "PASS", "scratch": True, "repo": None,
                                          "worktree": str(work), "launched_session": None,
                                          "started_at": when, "finished_at": when,
                                          "pid": DEAD, "process_identity": None, "rounds": 1,
                                          **extra})
        (directory / "result.md").write_text("result\n")
        return directory, work

    def replay_during_rename(self, plan):
        # The inventory saw the writer, but the workspace moves away during the check.
        scope = gc.old_run_scope

        def during_rename(directory, state, *args, **kw):
            tree = gc.own_tree(state)
            moved = tree.rename(tree.with_suffix(".bak"))
            try:
                return scope(directory, state, *args, **kw)
            finally:
                moved.rename(tree)

        with (patch.object(gc, "gc_candidates", return_value=iter(plan)),
              patch.object(gc, "old_run_scope", during_rename)):
            self.assertEqual(gc.gc(lambda _: None), [])

    def test_old_runs_stay_while_their_workspaces_are_open(self):
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        old = time.time() - 35 * DAY
        directory, wt, branch = self.receipt("archived", self.repo, started_at=old, finished_at=old)
        scratch, work = self.scratch("scratch", 35 * DAY)
        runs = [str(directory), str(scratch)]
        plan = [item for item in gc.gc_plan() if item["kind"] == "old-run"]
        self.assertCountEqual([item["path"] for item in plan], runs)
        with ((wt / "tracked").open("a") as checkout,
              (work / "crosscheck.md").open("a") as deliverable):
            for stream in (checkout, deliverable):
                stream.write("new work")
                stream.flush()
            for automatic in (False, True):
                preview = gc.gc_plan(automatic=automatic)
                self.assertEqual([item for item in preview if item.get("run") in runs], [])
            with patch.object(gc, "gc_candidates", return_value=iter(plan)):
                self.assertEqual(gc.gc(lambda _: None), [])

            self.replay_during_rename(plan)
            for run in (directory, scratch):
                self.assertTrue((run / "run.json").is_file())
            for stream in (checkout, deliverable):
                self.assertTrue(os.path.samefile(stream.name, stream.fileno()))
            self.assertTrue(self.branch_exists(self.repo, branch))
        self.assertEqual(gc.gc(lambda _: None), [str(scratch)])
        self.assertFalse(scratch.exists() or work.exists())
        self.assertEqual((wt / "tracked").read_text(), "base\nnew work")
        self.assertTrue((directory / "run.json").is_file() and self.branch_exists(self.repo, branch))
        (wt / "tracked").write_text("base\n")
        self.assertEqual(gc.gc(lambda _: None), [str(directory)])
        self.assertFalse(directory.exists() or wt.exists() or self.branch_exists(self.repo, branch))

    def test_manual_sweep_rechecks_activity_and_eligibility_for_stale_plans(self):
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        old = time.time() - 35 * DAY
        directory, wt, branch = self.receipt("archived", self.repo, started_at=old, finished_at=old)
        changed, changed_wt, changed_branch = self.receipt("changed", self.other, dirty=True)
        box = self.sandbox("smoke-open", age=2 * DAY)
        plan = gc.sweep_plan()
        self.assertCountEqual([item["path"] for item in plan], [str(wt), str(changed_wt), str(box)])
        run_record.save_state(changed, {**run_record.read_state(changed), "merged": False})
        with ((wt / "tracked").open("a") as checkout,
              (box / "fixture").open("a") as temp,
              patch.object(gc, "sweep_plan", return_value=plan)):
            checkout.write("not committed")
            checkout.flush()
            temp.write("in use")
            temp.flush()
            self.assertEqual(self.gc(), "gc: no eligible artifacts\n")
            self.assertGreater(os.fstat(checkout.fileno()).st_nlink, 0)
            self.assertGreater(os.fstat(temp.fileno()).st_nlink, 0)
            self.assertTrue(os.path.samefile(checkout.name, checkout.fileno()))
            self.assertTrue(os.path.samefile(temp.name, temp.fileno()))
            self.assertTrue(self.branch_exists(self.repo, branch))
            self.assertTrue(self.branch_exists(self.other, changed_branch))
            self.assertTrue((directory / "run.json").is_file())
            self.assertTrue(changed_wt.is_dir())
        out = self.gc()
        self.assertIn(f"gc: remove merged-worktree {wt}", out)
        self.assertIn(f"gc: remove smoke-sandbox {box}", out)
        self.assertIn(f"gc: remove old-run {directory}", out)
        for path in (directory, wt, box):
            self.assertFalse(path.exists())
        self.assertFalse(self.branch_exists(self.repo, branch))
        self.assertTrue(changed_wt.is_dir())
        self.assertTrue(self.branch_exists(self.other, changed_branch))

    def test_manual_sweep_rechecks_after_sizing_and_after_cleanup(self):
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        old = time.time() - 35 * DAY
        _, sizing_wt, sizing_branch = self.receipt("sizing", self.repo, started_at=old, finished_at=old)
        _, cleaning_wt, cleaning_branch = self.receipt("cleaning", self.other, started_at=old, finished_at=old)
        (cleaning_wt / "AGENTS.md").write_text("---\ncleanup: true\n---\n")
        corrected, corrected_wt, corrected_branch = self.receipt("corrected", self.repo, dirty=True)
        (corrected_wt / "AGENTS.md").write_text("---\ncleanup: rm -f build/out.o\n---\n")
        box = self.sandbox("smoke-sizing", age=2 * DAY)
        opened = {}

        with ExitStack() as open_files:
            def keep_open(path):
                target = path / ("fixture" if path == box else "tracked")
                handle = opened[path] = open_files.enter_context(target.open("a"))
                handle.write("unsaved edit")
                handle.flush()

            measure, cleanup = gc.tree_bytes, worktrees._run_cleanup_line

            def during_sizing(path):
                size = measure(path)
                if path in (sizing_wt, box):
                    keep_open(path)
                elif path == corrected_wt:
                    run_record.save_state(corrected, {**run_record.read_state(corrected),
                                                      "merged": False, "checkout_kept": True})
                return size

            def during_cleanup(path, *args, **kw):
                if path == cleaning_wt:
                    keep_open(path)
                return cleanup(path, *args, **kw)

            with (patch.object(gc, "tree_bytes", during_sizing),
                  patch.object(worktrees, "_run_cleanup_line", during_cleanup),
                  patch.object(worktrees.worker, "kill_marked")):
                self.gc()
            for path, handle in opened.items():
                self.assertGreater(os.fstat(handle.fileno()).st_nlink, 0, path)
                self.assertTrue(os.path.samefile(handle.name, handle.fileno()), path)
            self.assertTrue(self.branch_exists(self.repo, sizing_branch))
            self.assertTrue(self.branch_exists(self.other, cleaning_branch))
            self.assertTrue(self.branch_exists(self.repo, corrected_branch))
            self.assertTrue((corrected_wt / "build" / "out.o").exists())
            self.assertFalse((corrected / "cleanup.log").exists())
        with patch.object(worktrees.worker, "kill_marked"):
            self.gc()
        for path in (sizing_wt, cleaning_wt, box):
            self.assertFalse(path.exists(), path)
        self.assertFalse(self.branch_exists(self.repo, sizing_branch))
        self.assertFalse(self.branch_exists(self.other, cleaning_branch))
        self.assertTrue(corrected_wt.is_dir())
        self.assertTrue(self.branch_exists(self.repo, corrected_branch))

    def test_manual_sweep_rechecks_activity_before_destructive_fallbacks(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        old = time.time() - 35 * DAY
        _, pruned_wt, pruned_branch = self.receipt("pruned", self.repo, started_at=old, finished_at=old)
        shutil.rmtree(self.repo / ".git" / "worktrees" / pruned_wt.name)
        _, partial_wt, _ = self.receipt("partial", self.other)
        box = self.sandbox("smoke-partial", age=2 * DAY)
        self.partial_checkout(partial_wt)
        self.locked_tree(box)
        opened = {}
        with ExitStack() as open_files:
            def keep_open(path):
                handle = opened[path] = open_files.enter_context((path / "tracked").open("a"))
                handle.write("in progress")
                handle.flush()

            git_out, remove = run.git_out, retention.remove

            def during_git(repo, *args, **kw):
                result = git_out(repo, *args, **kw)
                if args[:2] == ("worktree", "remove") and Path(args[-1]) in (pruned_wt, partial_wt):
                    keep_open(Path(args[-1]))
                return result

            def during_remove(path, **kw):
                try:
                    return remove(path, **kw)
                except OSError:
                    if path == box and box.exists():
                        keep_open(box)
                    raise

            with (patch.object(run, "git_out", during_git),
                  patch.object(retention, "remove", during_remove)):
                self.gc()
            self.assertEqual(set(opened), {pruned_wt, partial_wt, box})
            for path, handle in opened.items():
                self.assertGreater(os.fstat(handle.fileno()).st_nlink, 0, path)
                self.assertTrue(os.path.samefile(handle.name, handle.fileno()), path)
            self.assertTrue(self.branch_exists(self.repo, pruned_branch))
            self.assertEqual(gc.leftovers(), {})
        os.utime(box, (time.time() - 2 * DAY, time.time() - 2 * DAY))
        (pruned_wt / "tracked").write_text("base\n")
        self.gc()
        self.assertFalse(pruned_wt.exists())
        self.assertFalse(self.branch_exists(self.repo, pruned_branch))
        self.assertIn(str(box), gc.leftovers())
        self.assertFalse((box / "tracked").exists())
        self.assertNotIn(str(partial_wt), gc.leftovers())
        self.assertEqual((partial_wt / "tracked").read_text(), "in progress")

    def test_manual_sweep_rechecks_activity_after_git_queries(self):
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory")
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc") / str(os.getpid())]))
        old = time.time() - 35 * DAY
        _, drawing_wt, drawing_branch = self.receipt("drawing", self.repo, started_at=old, finished_at=old)
        partial_wt = config.TMP / "smoke-partial"
        self.git(self.other, "worktree", "add", "-q", str(partial_wt), "-b", "ak/partial")
        (partial_wt / "output").mkdir()
        self.aged(partial_wt, 2 * DAY)
        partial_wt.chmod(0o555)
        self.addCleanup(lambda: partial_wt.exists() and partial_wt.chmod(0o755))
        opened = {}
        with ExitStack() as open_files:
            def keep_open(path):
                handle = opened[path] = open_files.enter_context(path.open("a"))
                handle.write("in progress")
                handle.flush()

            tool, git_in = gitcall.tool_run, orch.git_in

            def during_query(cmd, *args, **kw):
                if (cmd == ["git", "rev-parse", "--local-env-vars"]
                        and drawing_wt / "tracked" not in opened and drawing_wt.exists()):
                    keep_open(drawing_wt / "tracked")
                return tool(cmd, *args, **kw)

            def during_lookup(path, *args, **kw):
                if (Path(path) == partial_wt and "--git-common-dir" in args
                        and partial_wt / "output" / "edit" not in opened):
                    keep_open(partial_wt / "output" / "edit")
                return git_in(path, *args, **kw)

            with (patch.object(gitcall, "tool_run", during_query),
                  patch.object(orch, "git_in", during_lookup)):
                self.gc()
            self.assertIn(partial_wt / "output" / "edit", opened)
            for path, handle in opened.items():
                self.assertGreater(os.fstat(handle.fileno()).st_nlink, 0, path)
                self.assertTrue(os.path.samefile(handle.name, handle.fileno()), path)
            self.assertTrue(self.branch_exists(self.repo, drawing_branch))
            self.assertEqual(gc.leftovers(), {})
        self.gc()
        self.assertFalse(drawing_wt.exists())
        self.assertFalse(self.branch_exists(self.repo, drawing_branch))
        self.assertIn(str(partial_wt), gc.leftovers())
        self.assertFalse((partial_wt / "output" / "edit").exists())

    def test_stale_arguments_do_not_keep_runs_whose_workspaces_are_gone(self):
        old = time.time() - 35 * DAY
        directory, wt, branch = self.receipt("archived", self.repo, started_at=old, finished_at=old)
        scratch, work = self.scratch("scratch", 35 * DAY)
        runs = [str(directory), str(scratch)]
        plan = [item for item in gc.gc_plan() if item["kind"] == "old-run"]
        self.assertCountEqual([item["path"] for item in plan], runs)
        proc = self.root / "123"
        proc.mkdir()
        (proc / "cmdline").write_bytes(b"editor\0" + os.fsencode(wt / "tracked") + b"\0"
                                       + os.fsencode(work / "crosscheck.md") + b"\0")
        with patch.object(retention, "process_dirs", return_value=[proc]):
            self.assertFalse(any(item.get("run") in runs for item in gc.gc_plan()))
            self.replay_during_rename(plan)
            self.assertTrue(self.branch_exists(self.repo, branch))
            shutil.rmtree(wt)
            shutil.rmtree(work)
            cleanup = directory / "cleanup.log"
            cleanup.write_text("cleanup started\n")
            for automatic in (False, True):
                plan = gc.gc_plan(automatic=automatic)
                self.assertCountEqual([item["path"] for item in plan if item["kind"] == "old-run"], runs)
            with patch.object(worktrees.worker, "kill_marked",
                              side_effect=lambda mark: self.assertTrue(cleanup.exists())) as end:
                self.assertCountEqual(gc.gc(lambda _: None), runs)
            end.assert_called_once_with(worktrees._line_mark(wt))
            self.assertFalse((self.repo / ".git/worktrees" / wt.name).exists())
            self.assertTrue(self.branch_exists(self.repo, branch))

    def test_a_scratch_workspace_goes_only_with_its_run_directory(self):
        # Its files are what the run delivered: neither the collector nor the sweep takes
        # a workspace whose run directory stays, delivered or failed and a week past.
        _, delivered = self.scratch("delivered", 60)
        _, failed = self.scratch("failed", 8 * DAY, state="fail", verdict="FAIL",
                                 handed_back=time.time() - 8 * DAY + 1)
        ancient, ancient_work = self.scratch("ancient", 31 * DAY)
        planned = {item["path"] for item in gc.gc_plan() + gc.sweep_plan()}
        self.assertFalse({str(delivered), str(failed)} & planned, planned)
        out = self.gc()
        for work in (delivered, failed):
            self.assertTrue((work / "crosscheck.md").is_file(), out)
        # the month-old one goes in the step that takes its run directory
        self.assertIn(f"gc: remove old-run {ancient}", out)
        self.assertFalse(ancient.exists())
        self.assertFalse(ancient_work.exists())

    def test_gc_prunes_harness_entries_of_gone_sandboxes_and_checkouts(self):
        gone_smoke = str(config.TMP / "smoke-20260901-000000" / "agentkit-smoke")
        gone_box = str(config.TMP / "smoke-20260923-112603" / "home" / ".local" / "Xauthority")
        live_smoke = config.TMP / "smoke-20260923-120000" / "seat"
        live_smoke.mkdir(parents=True)
        gone_wt = str(config.WT / "20260901-0101-gone-work")
        other_tmp = str(config.TMP / "check4-20260903-190608" / "run-repo")
        code = str(config.CODE / "atoll")
        claude = self.root / ".claude.json"
        data = {"numStartups": 7, "projects": {
                    gone_smoke: {"hasTrustDialogAccepted": True},
                    code: {"hasTrustDialogAccepted": True, "allowedTools": ["Bäsh"]},
                    str(live_smoke): {"hasTrustDialogAccepted": True},
                    gone_wt: {"hasTrustDialogAccepted": True},
                    other_tmp: {"hasTrustDialogAccepted": True}},
                "mcpServers": {
                    "desktop": {"type": "stdio", "command": "python3",
                                "env": {"DISPLAY": ":99", "XAUTHORITY": gone_box}},
                    "browser": {"type": "stdio", "command": "npx",
                                "env": {"XAUTHORITY": str(self.root / "Xauthority")}}},
                "theme": "dark"}
        claude.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        claude.chmod(0o600)
        codex = self.root / ".codex" / "config.toml"
        codex.parent.mkdir()
        head = 'model = "gpt"\n# the owner\'s note\n'
        keep = (f'[projects."{code}"]\ntrust_level = "trusted"\n\n'
                f'[projects."{live_smoke}"]\ntrust_level = "trusted"\n\n')
        codex.write_text(
            head + f'[projects."{gone_smoke}"]\ntrust_level = "trusted"\n\n' + keep
            + f'[projects."{gone_wt}"]\ntrust_level = "trusted"\n\n'
            + "# --- agentkit browser bridge: managed by `ak browser mcp-register` ---\n"
            + '[mcp_servers.browser]\ncommand = "npx"\n'
            + f'env = {{ DISPLAY = ":99", XAUTHORITY = "{gone_box}" }}\n\n'
            + "# --- end agentkit browser bridge ---\n\n"
            + '[hooks.state."x:stop:0:0"]\ntrusted_hash = "sha256:1"\n')
        dry = self.gc("--dry-run")
        self.assertIn(f"gc: would prune harness-entries {claude}: 2 trust entries and "
                      "1 MCP servers name a gone smoke sandbox or checkout", dry)
        self.assertIn(f"gc: would prune harness-entries {codex}: 2 trust entries and "
                      "1 MCP servers", dry)
        out = self.gc()
        self.assertIn(f"gc: prune harness-entries {claude}", out)
        del data["projects"][gone_smoke], data["projects"][gone_wt], data["mcpServers"]["desktop"]
        self.assertEqual(claude.read_text(), json.dumps(data, indent=2, ensure_ascii=False))
        self.assertEqual(claude.stat().st_mode & 0o777, 0o600)
        self.assertEqual(codex.read_text(), head + keep
                         + "# --- agentkit browser bridge: managed by `ak browser mcp-register` ---\n"
                         + "# --- end agentkit browser bridge ---\n\n"
                         + '[hooks.state."x:stop:0:0"]\ntrusted_hash = "sha256:1"\n')
        self.assertNotIn("harness-entries", self.gc("--dry-run"))
        # Any layout the harness or a hand wrote: compact, another indent, inline tables.
        # Only the stale members go; every other byte stays where it was.
        for layout in ({}, {"separators": (",", ":")}, {"indent": 4}, {"indent": "\t"}):
            claude.write_text(json.dumps({"projects": {gone_smoke: {}, code: {"a": 1}},
                                          "mcpServers": {"desktop": {"env": {"X": gone_box}}},
                                          "theme": "dark"}, **layout))
            self.assertIn(f"gc: prune harness-entries {claude}", self.gc())
            self.assertEqual(claude.read_text(), json.dumps(
                {"projects": {code: {"a": 1}}, "mcpServers": {}, "theme": "dark"}, **layout))
        inline = (f'model = "gpt"\n'
                  f'mcp_servers = {{ browser = {{ command = "npx" }}, '
                  f'desktop = {{ command = "python3", env = {{ XAUTHORITY = "{gone_box}" }} }} }}\n'
                  f'\n[projects]\n"{code}" = {{ trust_level = "trusted" }}  # the owner\'s\n'
                  f'"{gone_smoke}" = {{ trust_level = "trusted" }}\n'
                  f'"{gone_wt}".trust_level = "trusted"\n')
        codex.write_text(inline)
        self.assertIn(f"gc: would prune harness-entries {codex}: 2 trust entries and "
                      "1 MCP servers", self.gc("--dry-run"))
        self.gc()
        self.assertEqual(codex.read_text(),
                         'model = "gpt"\nmcp_servers = { browser = { command = "npx" } }\n'
                         f'\n[projects]\n"{code}" = {{ trust_level = "trusted" }}  # the owner\'s\n')
        # A file that does not parse is left exactly as it is.
        broken = f'[projects."{gone_smoke}"]\ntrust_level = "trusted"\n[unclosed\n'
        codex.write_text(broken)
        truncated = json.dumps({"projects": {gone_smoke: {}}})[:-1]
        claude.write_text(truncated)
        self.assertNotIn("harness-entries", self.gc())
        self.assertEqual(codex.read_text(), broken)
        self.assertEqual(claude.read_text(), truncated)

    def test_remove_ephemeral_rechecks_open_output_under_lease(self):
        self_proc = [Path("/proc") / str(os.getpid())]
        self.stack.enter_context(patch.object(retention, "process_dirs", return_value=self_proc))

        def ephemeral_file(name, age=3 * DAY):
            path = config.TMP / name
            path.write_text("temp\n")
            self.assertTrue(retention.begin(path, "viewer"))
            receipt = retention.marker(path)
            now = time.time()
            record = {**retention.read_json(receipt), "created_at": now - age,
                      "finished_at": now - age, "pid": DEAD, "process_identity": None}
            receipt.write_text(json.dumps(record))
            for entry in (path, receipt):
                os.utime(entry, (now - age, now - age))
            return path

        def plan_for(path, now=None):
            items = retention.ephemeral_plan(now or time.time(), False, retention.process_paths())
            return next(item for item in items if item["path"] == str(path))

        # Opening a file for append right before the lease is taken protects both the file
        # and its receipt; once idle and replanned, removal still succeeds with one scan.
        for label, make_target in (
                ("dir", lambda: (box := self.sandbox("smoke-lease", age=3 * DAY), box / "fixture")),
                ("file", lambda: (view := ephemeral_file("view-lease.txt"), view))):
            with self.subTest(case=label):
                target, output = make_target()
                receipt = retention.marker(target)
                item = plan_for(target)
                flock, handles = fcntl.flock, []

                def before_lease(fd, mode):
                    if not handles:
                        handles.append(output.open("a"))
                    return flock(fd, mode)

                try:
                    with (patch.object(fcntl, "flock", before_lease),
                          patch.object(retention, "process_paths",
                                       wraps=retention.process_paths) as scan):
                        self.assertFalse(retention.remove_ephemeral(item))
                    self.assertEqual(scan.call_count, 1)
                    self.assertEqual(len(handles), 1)
                    handles[0].write("late output")
                    handles[0].flush()
                    self.assertEqual(os.fstat(handles[0].fileno()).st_nlink, 1)
                    self.assertTrue(os.path.samefile(output, handles[0].fileno()))
                    self.assertTrue(output.read_bytes().endswith(b"late output"))
                    self.assertTrue(receipt.is_file())
                finally:
                    for handle in handles:
                        handle.close()
                # Replan once idle and expired again: only the collector's own receipt fd
                # is open during removal, so cleanup succeeds in one process scan.
                replanned = plan_for(target, now=time.time() + 2 * DAY)
                with patch.object(retention, "process_paths", wraps=retention.process_paths) as scan:
                    self.assertTrue(retention.remove_ephemeral(replanned))
                self.assertEqual(scan.call_count, 1)
                self.assertFalse(target.exists())
                self.assertFalse(receipt.exists())

        # Another descriptor on the same receipt (same process or foreign) pins both dirs and files.
        for label, target in (("dir-receipt", self.sandbox("smoke-receipt", age=3 * DAY)),
                              ("file-receipt", ephemeral_file("view-receipt.txt"))):
            with self.subTest(case=label):
                receipt = retention.marker(target)
                item = plan_for(target)
                with receipt.open("r"):
                    self.assertFalse(retention.remove_ephemeral(item))
                    self.assertTrue(target.exists() and receipt.is_file())
                other = self.root / f"proc-{label}" / str(DEAD)
                (other / "fd").mkdir(parents=True)
                (other / "fd" / "3").symlink_to(receipt)
                with patch.object(retention, "process_dirs", return_value=[*self_proc, other]):
                    self.assertFalse(retention.remove_ephemeral(item))
                    self.assertTrue(target.exists() and receipt.is_file())
                self.assertTrue(retention.remove_ephemeral(item))
                self.assertFalse(target.exists() or receipt.exists())

        # A writer open before the lease that flushes and closes during the process scan
        # is still caught by the post-scan tree check for both directories and files.
        for label, make_target in (
                ("dir-close", lambda: (box := self.sandbox("smoke-close", age=3 * DAY), box / "fixture")),
                ("file-close", lambda: (view := ephemeral_file("view-close.txt"), view))):
            with self.subTest(case=label):
                target, output = make_target()
                receipt = retention.marker(target)
                item = plan_for(target)
                with output.open("a") as writer:
                    def close_during_scan():
                        if not writer.closed:
                            writer.write("new output")
                            writer.close()
                        return self_proc

                    with (patch.object(retention, "process_dirs", close_during_scan),
                          patch.object(retention, "process_paths",
                                       wraps=retention.process_paths) as scan):
                        self.assertFalse(retention.remove_ephemeral(item))
                    self.assertEqual(scan.call_count, 1)
                self.assertTrue(output.read_bytes().endswith(b"new output"))
                self.assertTrue(receipt.is_file())

        # Unavailable inventory, changed snapshot and contested lease stay conservative and
        # do not run extra process scans.
        guarded = self.sandbox("smoke-guarded", age=3 * DAY)
        receipt = retention.marker(guarded)
        item = plan_for(guarded)
        with patch.object(retention, "process_dirs", side_effect=OSError):
            self.assertFalse(retention.remove_ephemeral(item))
        self.assertTrue(guarded.is_dir() and receipt.is_file())
        with receipt.open("r") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            with (patch.object(retention, "process_paths", wraps=retention.process_paths) as scan,
                  self.assertRaises(BlockingIOError)):
                retention.remove_ephemeral(item)
            self.assertEqual(scan.call_count, 0)
        self.assertTrue(guarded.is_dir() and receipt.is_file())
        (guarded / "fixture").write_text("changed\n")
        with patch.object(retention, "process_paths", wraps=retention.process_paths) as scan:
            self.assertFalse(retention.remove_ephemeral(item))
        self.assertEqual(scan.call_count, 1)
        self.assertTrue(guarded.is_dir() and receipt.is_file())

if __name__ == "__main__":
    unittest.main(verbosity=2)
