"""An interrupted file copy leaves no partial working file in a review checkout."""

from contextlib import nullcontext, suppress
import errno
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agentkit import config, gitcall, host, record, review_space, turns
from fixtures.akbin import boxable

RO_BOX = ("bwrap", "--unshare-user", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc")

SANDBOX = f"{gitcall.SANDBOX_PREFIX}fixture"
COPY = """import os, sys
from pathlib import Path
from agentkit import review_space
with review_space.for_copy(Path(sys.argv[1]), Path(sys.argv[2]), os.scandir, print):
    print("copying", flush=True)
    sys.stdin.readline()
    os._exit(1)
"""


def tree(root, exact=True):
    """Each path below `root`: mode, user xattr, content or link target and a non-directory's
    mtime; `exact` adds every mtime, the inode and the link count."""
    state = {}
    for here, dirs, names in os.walk(root):
        for name in dirs + names:
            path = Path(here, name)
            info, xattr = os.lstat(path), None
            with suppress(OSError):
                xattr = os.getxattr(path, "user.mime_type", follow_symlinks=False)
            kind = stat.S_IFMT(info.st_mode)
            state[str(path.relative_to(root))] = (
                info.st_mode, xattr, os.readlink(path) if kind == stat.S_IFLNK
                else path.read_bytes() if kind == stat.S_IFREG else None,
                *((info.st_mtime_ns, info.st_ino, info.st_nlink) if exact
                  else () if kind == stat.S_IFDIR else (info.st_mtime_ns,)))
    return state


def work(root, exact=False):
    """`tree` without git data or the root's test sandbox."""
    return {path: value for path, value in tree(root, exact).items()
            if path.split("/")[0] not in (".git", SANDBOX)}


class FreshReviewerCopy(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_HOST_READINGS": "{}"}))
        self.enterContext(patch.object(config, "HOME", self.root / ".agentkit"))
        self.round, self.logs = self.root / "round-1", []
        self.round.mkdir()

    def make_repo(self):
        repo = self.root / "acme"
        work_file, tool = repo / "work.txt", repo / "bin/tool.sh"
        tool.parent.mkdir(parents=True)
        work_file.write_text("ordinary work\n")
        tool.write_text("#!/bin/sh\necho ok\n")
        tool.chmod(0o755)
        for args in (("init", "-q", "-b", "ak/fix-api"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@localhost"), ("add", "."),
                     ("commit", "-q", "-m", "init")):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
        for path, kind in ((work_file, b"text/plain"), (tool, b"text/x-shellscript")):
            with suppress(OSError):     # a file system without user xattrs copies none
                os.setxattr(path, "user.mime_type", kind)
        os.utime(tool, ns=(1_700_000_000_000_000_000,) * 2)
        (repo / "rel.link").symlink_to("../unrelated/target.txt")
        os.utime(repo / "rel.link", ns=(1_690_000_000_123_456_000,) * 2, follow_symlinks=False)
        (repo / "empty").mkdir()
        (repo / SANDBOX).mkdir()
        (repo / SANDBOX / "leftover.txt").write_text("skip me\n")
        (repo / ".git/source-only").write_text("source git\n")
        return repo

    def test_wait_prices_each_name_at_the_destination_until_the_inputs_fit(self):
        repo = self.make_repo()
        (repo / ".git/info/exclude").write_text("local/\n")
        nested = repo / "local" / SANDBOX
        nested.mkdir(parents=True)
        name = os.fsdecode(b"first\n\xff")
        unit = 65536
        with (nested / name).open("wb") as file:
            file.truncate(unit + 1)
        os.link(nested / name, nested / "second")
        (nested / "link").symlink_to(name)
        (repo / "local/other").symlink_to(SANDBOX)
        target = self.round / "review-checkout"
        out = self.round / "reviewer-pr-retry1"
        self.round.rmdir()

        def room(local, backing):
            os.environ["AK_HOST_READINGS"] = json.dumps(dict(
                disk_used_mb=100, disk_free_mb=local / 1024**2, virtiofs_free_mb=[backing / 1024**2]))

        def wait(delay):
            self.assertGreater(delay, 0)
            self.assertFalse(target.exists())
            clone.assert_not_called()
            self.assertLessEqual(clock.sleep.call_count, 2)
            if clock.sleep.call_count == 1:
                room(4 * unit, 10 * unit)
            else:
                (nested / name).write_bytes(b"x")

        # Two tracked files and two independent copies of a sparse file, each rounded up.
        room(10 * unit, 6 * unit - 0.25)
        with patch.object(gitcall, "_review_git_inputs", return_value=None), \
                patch.object(host, "disk_use", wraps=host.disk_use) as disk, \
                patch.object(os, "statvfs", return_value=SimpleNamespace(f_frsize=unit)) as fs, \
                patch.object(gitcall, "clone_borrowing", wraps=gitcall.clone_borrowing) as clone, \
                patch.object(review_space, "time") as clock:
            clock.sleep.side_effect = wait
            with gitcall.reviewer_checkout(repo, out, self.logs.append) as ready:
                self.assertEqual(clock.sleep.call_count, 2)
                clone.assert_called_once()
                self.assertEqual((ready / "local" / SANDBOX / "second").read_bytes(), b"x")
                self.assertEqual(work(ready), work(repo))
        self.assertEqual([call.args for call in disk.call_args_list], [(self.round,)] * 3)
        self.assertEqual([call.args for call in fs.call_args_list], [(self.round,)] * 3)
        self.assertEqual(len(self.logs), 1)
        self.assertIn(f"need {6 * unit} bytes, {6 * unit - 1} bytes free", self.logs[0])

    def test_unknown_allocation_unit_still_waits_for_logical_bytes(self):
        repo = self.make_repo()
        size = sum((repo / name).stat().st_size for name in ("work.txt", "bin/tool.sh"))
        with patch.object(gitcall, "_review_git_inputs", return_value=None), \
                patch.object(os, "statvfs", side_effect=[OSError, SimpleNamespace(f_frsize=None)]), \
                patch.object(host, "disk_use", side_effect=[(0, (size - 1) / 1024**2),
                                                           (0, size / 1024**2)]), \
                patch.object(review_space, "time") as clock, \
                gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append) as copy:
            clock.sleep.assert_called_once()
            self.assertEqual(work(copy), work(repo))

    def wait_then_clone(self, src, initial_room, on_wait, check=lambda _ready, _reserved: None):
        seen, events, start = {}, [], gitcall.clone_borrowing

        def clone(*args, **kwargs):
            seen["reserved"] = self.reserved()
            events.append("clone")
            return start(*args, **kwargs)

        def pause(delay):
            self.assertGreater(delay, 0)
            self.assertFalse((self.round / "review-checkout").exists())
            with config.seat_file_lock(config.STATE / "review-space.lock", wait=False) as free:
                self.assertTrue(free)
            events.append("wait")
            self.assertLess(len(events), 2)
            on_wait()

        self.room(initial_room)
        with patch.object(review_space, "time", SimpleNamespace(sleep=pause)), \
                patch.object(gitcall, "clone_borrowing", clone):
            with gitcall.reviewer_checkout(src, self.round / "reviewer", self.logs.append) as ready:
                check(ready, seen["reserved"])
        self.assertEqual(events, ["wait", "clone"])

    def test_wait_reserves_private_git_metadata_and_working_dirs_not_borrowed_objects(self):
        repo = self.make_repo()
        mib = 1024**2
        with (repo / "payload").open("wb") as file:
            file.truncate(6 * mib)
        with (repo / ".git/objects/unrelated").open("wb") as file:
            file.truncate(64 * mib)
        exclude = repo / ".git/info/exclude"
        exclude.write_bytes(b"")
        # Ignored, the payload costs its working file alone.
        (repo / ".gitignore").write_text("payload\n")

        # Even with an empty exclude file, Git's own files exceed 32 KiB above the 6 MiB payload.
        self.wait_then_clone(
            repo, 6 + 32768 / mib, lambda: self.room(32),
            lambda ready, _r: self.assertEqual(
                ((ready / "payload").stat().st_size, (ready / ".git/info/exclude").read_bytes()),
                (6 * mib, b"")))

        # Recompute metadata before a fresh admission: shrinking exclude lets a 7 MiB ceiling pass.
        exclude.write_bytes(b"# ignored comment\n" * (2 * mib // 18))
        self.wait_then_clone(
            repo, 7, lambda: exclude.write_bytes(b""),
            lambda ready, _r: self.assertEqual((ready / ".git/info/exclude").read_bytes(), b""))

        # Working-tree directory entries and unknown-unit metadata fallback each trigger a wait.
        (repo / "payload").unlink()
        for idx in range(64):
            (repo / "dirs" / f"d{idx}").mkdir(parents=True)
        with patch.object(os, "statvfs", return_value=SimpleNamespace(f_frsize=65536)):
            self.wait_then_clone(repo, 2, lambda: self.room(32))

        exclude.write_bytes(b"# ignored comment\n" * (2 * mib // 18))
        with patch.object(os, "statvfs", side_effect=OSError):
            self.wait_then_clone(
                repo, 1, lambda: self.room(32),
                lambda ready, _r: self.assertEqual((ready / ".git/info/exclude").read_bytes(),
                                                   exclude.read_bytes()))

    def test_first_snapshot_reserves_only_what_git_stores_anew(self):
        repo, mib, git = self.make_repo(), 1024**2, gitcall.git
        (repo / ".git/info/exclude").write_text("cache\n")
        folder = repo / "data\nset"
        folder.mkdir()
        data, cache = folder / os.fsdecode(b"new\xff"), repo / "cache"
        data.write_bytes(os.urandom(mib))
        cache.write_bytes(os.urandom(mib))
        (repo / "data.link").symlink_to(cache)
        nested = repo / "nested"
        git(self.root, "clone", "-q", str(repo), str(nested))
        (nested / "big").write_bytes(os.urandom(mib))

        def price():
            """Bytes reserved, never under what the ready copy takes."""
            held, step, index = [], gitcall.reviewer_changes, (repo / ".git/index").read_bytes()

            def snapshot(*args):
                held.append(self.reserved())
                return step(*args)

            with patch.object(gitcall, "reviewer_changes", snapshot), \
                    gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append) as copy:
                used = sum(p.lstat().st_blocks * 512 for p in (copy, *copy.rglob("*")))
            self.assertLessEqual(used, held[0])
            self.assertEqual((repo / ".git/index").read_bytes(), index)
            return held[0]

        self.room(100)
        untracked = price()
        git(repo, "add", "--", data.relative_to(repo), "data.link", "work.txt")
        git(repo, "commit", "-q", "-m", "data")
        clean = price()
        # One new blob: not the cache, the link's target or the nested repository's files.
        self.assertTrue(mib < untracked - clean < 1.5 * mib, (untracked, clean))
        # Touched is not changed, and telling so leaves the source's index as it was.
        os.utime(data, (1, 1))
        self.assertEqual(price(), clean)
        data.write_bytes(os.urandom(mib))
        self.assertGreater(price(), clean + mib)
        # The snapshot starts from HEAD, where no index flag hides the edit.
        git(repo, "update-index", "--assume-unchanged", "--", data.relative_to(repo))
        self.assertGreater(price(), clean + mib)
        git(repo, "update-index", "--no-assume-unchanged", "--", data.relative_to(repo))
        git(repo, "commit", "-qam", "edited")
        self.assertLess(price(), clean + mib / 2)

        # Many small files: each has an object, and its directory and index entries.
        for number in range(600):
            (folder / f"{number:04d}").write_text(f"{number}\n")
        price()
        # Each staged folder has a tree besides the one of its files as they are now.
        for number in range(600):
            (folder / f"d{number}").mkdir()
            (folder / f"d{number}/file").write_text(f"staged {number}\n")
        git(repo, "add", "--", folder.relative_to(repo))
        for number in range(600):
            (folder / f"d{number}/file").write_text(f"edited {number}\n")
        price()
        # None is staged once committed, also where a file has the name of the commit compared with.
        git(repo, "commit", "-qam", "folders")
        committed = price()
        (repo / "HEAD").write_text("head\n")
        git(repo, "add", "HEAD")
        git(repo, "commit", "-q", "-m", "HEAD")
        self.assertLess(price(), committed + mib)
        shutil.rmtree(folder)
        price()

        # What Git can't tell counts as changed: a failed listing, or ignore rules the copy lacks.
        listing = gitcall._listing

        def fails(wt, *args, **kwargs):
            if "status" in args:
                raise config.Error("unreadable")
            return listing(wt, *args, **kwargs)

        with patch.object(gitcall, "_listing", fails):
            self.assertGreater(price(), clean + mib)
        (repo / ".git/info/exclude").write_text("")
        (self.root / "ignore").write_text("cache\n")
        git(repo, "config", "core.excludesFile", str(self.root / "ignore"))
        self.assertGreater(price(), clean + mib)

    def test_linked_worktree_reserves_shared_and_own_git_metadata_without_siblings(self):
        repo = self.make_repo()
        mib = 1024**2
        linked, sibling = self.root / "acme-linked", self.root / "acme-sibling"
        gitcall.git(repo, "worktree", "add", "-q", "-b", "ak/linked", str(linked))
        gitcall.git(repo, "worktree", "add", "-q", "-b", "ak/sibling", str(sibling))
        self.assertTrue((linked / ".git").is_file())
        head = gitcall.git(repo, "rev-parse", "HEAD")
        blob = gitcall.git(linked, "rev-parse", "HEAD:work.txt")
        # Grow linked's own index (~500 KiB -> ~1 MiB for transient + private indexes).
        entries = "".join(f"100644 {blob}\tstaged/f{n:05d}\n" for n in range(6000))
        gitcall.git(linked, "update-index", "--index-info", data=entries)
        gitcall.git(linked, "update-ref", "refs/worktree/private", head)
        # Borrowed objects, main index and sibling worktree must never be charged.
        for path, size in ((repo / ".git/objects/unrelated", 64),
                           (repo / ".git/worktrees" / sibling.name / "index", 32),
                           (repo / ".git/index", 32)):
            with path.open("wb") as file:
                file.truncate(size * mib)
        exclude = repo / ".git/info/exclude"
        exclude.write_bytes(b"")

        self.wait_then_clone(linked, 0.8, lambda: self.room(8),
                             lambda ready, _r: self.assertEqual(work(ready), work(linked)))
        (repo / ".git/packed-refs").write_text(
            "# pack-refs with: peeled fully-peeled sorted \n"
            + "".join(f"{head} refs/heads/r{n:05d}\n" for n in range(15000)))
        exclude.write_bytes(b"# shared exclude\n" * (mib // 17))
        self.wait_then_clone(
            linked, 2, lambda: self.room(8),
            lambda ready, _r: self.assertEqual(
                ((ready / ".git/info/exclude").read_bytes(), work(ready)),
                (exclude.read_bytes(), work(linked))))

    def test_compressed_index_and_reftable_sources_reserve_expanded_copy_sizes(self):
        repo = self.make_repo()
        blob = gitcall.git(repo, "rev-parse", "HEAD:work.txt")
        entries = "".join(
            f"100644 {blob}\tservices/billing/src/main/java/com/acme/billing/Handler{n:05d}.java\n"
            for n in range(6000))
        gitcall.git(repo, "update-index", "--index-info", data=entries)
        gitcall.git(repo, "commit", "-q", "-m", "many")
        for mode, cmd in (("v4", ("update-index", "--index-version", "4")),
                          ("split", ("update-index", "--split-index")),
                          ("sparse", ("sparse-checkout", "set", "--cone", "--sparse-index", "bin"))):
            with self.subTest(mode=mode):
                gitcall.git(repo, *cmd)
                self.wait_then_clone(
                    repo, 0.5, lambda: self.room(32),
                    lambda ready, res: self.assertGreaterEqual(
                        res, 3 * (ready / ".git/index").stat().st_blocks * 512))

        rt = self.root / "reftable-acme"
        rt.mkdir()
        gitcall.git(rt, "init", "-q", "--ref-format=reftable", "-b", "ak/fix-api")
        (rt / "work.txt").write_text("x\n")
        gitcall.git(rt, "add", ".")
        gitcall.git(rt, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
                    "commit", "-q", "-m", "init")
        head = gitcall.git(rt, "rev-parse", "HEAD")
        gitcall.git(rt, "update-ref", "--stdin",
                    data="".join(f"create refs/heads/r{n:05d} {head}\n" for n in range(15000)))
        gitcall.git(rt, "pack-refs", "--all")
        self.wait_then_clone(
            rt, 0.75, lambda: self.room(32),
            lambda ready, res: self.assertGreaterEqual(
                res, (ready / ".git/packed-refs").stat().st_blocks * 512))

    def room(self, disk, *backing):
        os.environ["AK_HOST_READINGS"] = json.dumps(dict(
            disk_used_mb=100, disk_free_mb=disk, virtiofs_free_mb=backing))

    def reserved(self):
        return sum(int(p.name.split("-")[1]) for p in (config.STATE / "review-space").iterdir())

    def save_record(self, size):
        """A running run's record of exactly `size` bytes, as `record._write_state` lays it out."""
        state = dict(state="running", pid=os.getpid(), silence_minutes=record.SILENCE_MINUTES,
                     ceiling_hours=record.CEILING_HOURS, summary="")
        state["summary"] = "x" * (size - len(json.dumps(state, indent=2)))
        receipt = self.root / "run.json"
        receipt.write_text(json.dumps(state, indent=2))
        self.assertEqual(receipt.stat().st_size, size)
        return receipt

    def copy(self, size, wait=None, parent=None):
        """`for_copy` of `size` MiB, which fails the test if it waits without a `wait`. Each step
        outside the decision finds its lock free."""
        source = self.root / f"{size}-mib"
        source.mkdir(exist_ok=True)
        with (source / "data").open("wb") as file:
            file.truncate(size * 1024**2)

        def unlocked(step):
            def checked(*args):
                with config.seat_file_lock(config.STATE / "review-space.lock", wait=False) as free:
                    self.assertTrue(free)
                return step(*args)
            return checked

        clock = SimpleNamespace(sleep=unlocked(wait or (lambda _delay: self.fail("waited"))))
        self.enterContext(patch.object(review_space, "time", clock))
        return review_space.for_copy(source, parent or self.round, unlocked(os.scandir),
                                     unlocked(self.logs.append))

    def test_a_copy_reserves_its_bytes_until_it_ends_or_its_process_dies(self):
        self.room(10)
        claims = config.STATE / "review-space"
        with self.copy(6):
            pass
        (claims / "notes-1-2").write_text("not a claim\n")
        other = subprocess.Popen(
            [sys.executable, "-B", "-c", COPY, self.root / "6-mib", self.round], cwd=REPO,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(other.communicate)
        self.assertEqual(other.stdout.readline(), "copying\n")
        waits = []

        def die(delay):
            waits.append(delay)
            other.communicate("\n")
            self.assertEqual(other.returncode, 1)

        with self.copy(2), self.copy(1):
            pass
        with self.copy(6, die):
            self.assertEqual(len(waits), 1)
            # The ended copies' claims are gone; only this one's and the unrelated file are left.
            self.assertEqual(len(os.listdir(claims)), 2)
        self.assertEqual((claims / "notes-1-2").read_text(), "not a claim\n")
        self.assertEqual(len(self.logs), 1)
        self.assertIn(f"need {6 * 1024**2} bytes, {4 * 1024**2} bytes free", self.logs[0])

    def test_a_failed_or_stopped_copy_releases_its_bytes(self):
        self.room(10)
        with self.assertRaises(ZeroDivisionError), self.copy(6):
            raise ZeroDivisionError
        first = self.copy(6)
        first.__enter__()
        # A stop that lands as the room returns ends the copy with its claim already made.
        with patch.object(record, "stop_check", side_effect=[None, record.StopRequested]), \
                self.assertRaises(record.StopRequested), \
                self.copy(6, lambda _delay: first.__exit__(None, None, None)):
            self.fail("stopped copy started")
        with self.copy(10):
            pass

    def test_a_review_holds_its_bytes_through_its_first_snapshot_only(self):
        repo, git = self.make_repo(), gitcall.git
        before = work(repo, exact=True)
        self.room(20)

        def step(name):
            held = review_space._claimed(config.STATE / "review-space", self.round.stat().st_dev)[0]
            events.append((name, held > 0))
            if name == failing:
                raise ZeroDivisionError

        def prepare(copy):
            (copy / "work.txt").write_text("prepared\n")
            step("prepare")

        def watch(wt, *args, **kwargs):
            if "add" in args:
                step("snapshot")
            return git(wt, *args, **kwargs)

        ready = [("prepare", True), ("snapshot", True)]
        for failing, expected in (("prepare", ready[:1]), ("snapshot", ready),
                                  ("model", [*ready, ("model", False), ("snapshot", False)]),
                                  (None, [*ready, ("model", False), ("snapshot", False)])):
            with self.subTest(failing=failing), patch.object(gitcall, "git", watch):
                events = []
                with self.assertRaises(ZeroDivisionError) if failing else nullcontext(), \
                        gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append,
                                                  prepare) as copy:
                    (copy / "work.txt").write_text("private change\n")
                    step("model")
                self.assertEqual(events, expected)
                failing = None
                step("ended")
                self.assertEqual(events[-1], ("ended", False))
                saved = self.round / "reviewer-changes.patch"
                self.assertEqual(os.listdir(self.round), [saved.name] if len(expected) > 2 else [])
                if saved.exists():
                    self.assertIn("-prepared\n+private change\n", saved.read_text())
                    saved.unlink()
                self.assertEqual(work(repo, exact=True), before)

    def test_copies_on_two_devices_share_only_a_backing_volume(self):
        other, stat_path = self.root / "other", os.stat

        def devices(path, *args, **kwargs):
            return SimpleNamespace(st_dev=7) if path == other else stat_path(path, *args, **kwargs)

        self.enterContext(patch.object(os, "stat", devices))
        self.room(10)
        with self.copy(6), self.copy(6, parent=other):
            pass
        self.room(10, 12)
        with self.copy(6), self.copy(6, parent=other):
            pass
        self.room(10, 11)
        with self.copy(6), self.copy(6, lambda _delay: self.room(10, 12), other):
            self.assertEqual(len(self.logs), 1)
            self.assertIn(f"{5 * 1024**2} bytes free", self.logs[0])

    def test_a_copy_leaves_room_to_replace_its_run_record_as_it_grows(self):
        mib, unit, waits = 1024**2, 4096, []
        self.enterContext(patch.object(os, "statvfs", return_value=SimpleNamespace(f_frsize=unit)))
        receipt = self.save_record(2 * mib)
        self.room(8 + unit / mib)
        with self.copy(6):
            self.assertEqual(self.reserved(), 8 * mib + unit)
            # The next save may be the first to carry a wait's mark.
            turns.mark_wait(self.root, review_space.POLL, "review space")
            self.assertGreater(receipt.stat().st_size, 2 * mib)
            self.assertLessEqual(6 * mib + receipt.stat().st_size, self.reserved())

        def wait(delay):
            waits.append(delay)
            if len(waits) == 1:     # enough for the record as it was, not as it is now
                self.save_record(3 * mib)
                self.room(8.5)
            else:
                self.assertEqual(len(waits), 2)
                self.room(9 + 2 * unit / mib)

        self.room(8)
        with self.copy(6, wait):
            self.assertEqual(len(waits), 2)
            self.assertLessEqual(6 * mib + receipt.stat().st_size, self.reserved())
        self.assertEqual(len(self.logs), 1)

        # Copies side by side each keep their own.
        self.save_record(2 * mib)
        self.room(10)
        with self.copy(3), self.copy(3, lambda _delay: self.room(10.5)):
            self.assertEqual(len(self.logs), 2)
            self.assertGreater(self.reserved(), 10 * mib)

    def test_a_run_record_that_grows_while_the_decision_waits_its_turn_is_counted(self):
        mib, lock = 1024**2, config.seat_file_lock
        receipt = self.save_record(1024)

        def queued(path, wait=True):
            if wait and path.name == "review-space.lock" and receipt.stat().st_size < mib:
                self.save_record(2 * mib)
            return lock(path, wait)

        self.room(7)
        with patch.object(config, "seat_file_lock", queued), \
                self.copy(6, lambda _delay: self.room(9)):
            self.assertEqual(len(self.logs), 1)
            self.assertLessEqual(6 * mib + receipt.stat().st_size, self.reserved())

    def test_only_a_regular_run_record_on_the_copys_device_takes_room(self):
        receipt, other, stat_path = self.save_record(2 * 1024**2), self.root / "other", os.stat

        def devices(path, *args, **kwargs):
            return SimpleNamespace(st_dev=7) if path == other else stat_path(path, *args, **kwargs)

        self.room(6)
        with patch.object(os, "stat", devices), self.copy(6, parent=other):
            pass
        kept = receipt.rename(self.root / "kept.json")
        for make in (lambda: None, lambda: receipt.symlink_to(kept), lambda: os.mkfifo(receipt)):
            make()
            before = receipt.lstat() if os.path.lexists(receipt) else None
            with self.subTest(before=before), self.copy(6):
                self.assertEqual(self.reserved(), 6 * 1024**2)
            self.assertEqual(os.path.lexists(receipt), before is not None)
            receipt.unlink(missing_ok=True)

    def test_waiting_for_copy_space_leaves_special_run_records_alone(self):
        record.save_state(self.root, dict(state="running", pid=os.getpid(), summary="in progress"))
        receipt = self.root / "run.json"
        stored = receipt.rename(self.root / "stored.json")
        before = stored.read_bytes()
        receipt.symlink_to(stored)
        waits = []

        def free(delay):
            waits.append(delay)
            self.room(12)

        self.room(4)
        with self.copy(6, free):
            self.assertTrue(receipt.is_symlink())
            self.assertTrue(receipt.samefile(stored))
            self.assertEqual(stored.read_bytes(), before)
            self.assertEqual(self.reserved(), 6 * 1024**2)
        self.assertEqual(len(waits), 1)

        receipt.unlink()
        os.mkfifo(receipt)
        for held_writer in (False, True):
            with self.subTest(held_writer=held_writer):
                fd = os.open(receipt, os.O_RDWR) if held_writer else None
                try:
                    self.room(4)
                    with self.copy(6, free):
                        self.assertTrue(stat.S_ISFIFO(receipt.lstat().st_mode))
                finally:
                    if fd is not None:
                        os.close(fd)
        self.assertEqual(len(waits), 3)

        # A restored symlink to a stopped receipt stops the wait and stays a link.
        receipt.unlink()
        stored.write_text(json.dumps(dict(state="stopped", run_id=self.root.name, verdict="STOPPED")))
        receipt.symlink_to(stored)
        self.room(4)
        with self.assertRaises(record.StopRequested):
            with self.copy(6, free):
                self.fail("stopped copy started")
        self.assertTrue(receipt.is_symlink() and receipt.samefile(stored))

    def test_a_copy_that_ends_during_a_decision_is_still_counted(self):
        self.room(10)
        first, disk_use = self.copy(6), host.disk_use
        first.__enter__()

        def ends(path):
            read = disk_use(path)
            if not waits:
                self.room(4)
                first.__exit__(None, None, None)
            return read

        waits = []

        def wait(delay):
            waits.append(delay)
            self.room(6)

        with patch.object(host, "disk_use", ends), self.copy(6, wait):
            self.assertEqual(len(waits), 1)

    def test_a_copy_that_cannot_claim_its_bytes_never_starts(self):
        self.room(10)
        for failing in ((tempfile, "mkstemp"), (Path, "mkdir"), (review_space.fcntl, "flock")):
            with self.subTest(failing=failing[1]):
                broken = patch.object(*failing, side_effect=OSError(errno.EIO, "broken"))
                copy = self.copy(6)
                with broken, self.assertRaisesRegex(config.Error, "could not reserve"), copy:
                    self.fail("unreserved copy started")
        full = patch.object(tempfile, "mkstemp", side_effect=OSError(errno.ENOSPC, "full"))
        copy = self.copy(6, lambda _delay: full.stop())
        full.start()
        with copy:
            self.assertEqual(len(self.logs), 1)

    def test_stop_during_a_wait_for_full_backing_disk_wins_even_when_room_returns(self):
        repo = self.make_repo()
        receipt = self.root / "run.json"
        receipt.write_text(json.dumps(dict(state="running", pid=os.getpid())))
        os.environ["AK_HOST_READINGS"] = json.dumps(dict(virtiofs_free_mb=[0]))

        def stop(delay):
            self.assertFalse(record.held_locks())
            state = json.loads(receipt.read_text())
            mark = state["transient_wait"]
            self.assertEqual(mark["pid"], os.getpid())
            self.assertEqual(mark["until"], mark["since"] + delay)
            receipt.write_text(json.dumps(dict(state="stopped")))
            os.environ["AK_HOST_READINGS"] = json.dumps(dict(disk_used_mb=100, disk_free_mb=100))

        with patch.object(gitcall, "clone_borrowing", side_effect=self.fail), \
                patch.object(review_space, "time", SimpleNamespace(sleep=stop)), \
                self.assertRaises(record.StopRequested):
            with gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append):
                self.fail("stopped review started")
        self.assertIn("0 bytes free", self.logs[0])
        self.assertEqual(os.listdir(self.round), [])

    def test_partial_copy_error_omits_incomplete_file_and_keeps_rest(self):
        repo = self.make_repo()
        (repo / "build").mkdir()
        artifact = repo / "build/flaky.o"
        artifact.write_bytes(b"transient object\n")
        before = work(repo, exact=True)
        expected = {path: value for path, value in work(repo).items() if path != "build/flaky.o"}
        self.assertEqual(expected["bin/tool.sh"][0] & 0o777, 0o755)
        self.assertEqual(expected["rel.link"][2], "../unrelated/target.txt")
        real_copyfile = shutil.copyfile

        for exc, warn in (
                (OSError(errno.ESTALE, os.strerror(errno.ESTALE), str(artifact)), True),
                (FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(artifact)), False)):
            with self.subTest(warn=warn):
                self.logs.clear()

                def partial_failure(src, dst, *args, **kwargs):
                    if Path(src) == artifact:
                        Path(dst).write_bytes(b"partial")
                        raise exc
                    return real_copyfile(src, dst, *args, **kwargs)

                with patch.object(shutil, "copyfile", partial_failure), \
                        gitcall.reviewer_checkout(repo, self.round / "reviewer",
                                                  self.logs.append) as checkout:
                    self.assertEqual(checkout, self.round / "review-checkout")
                    self.assertFalse(os.path.lexists(checkout / "build/flaky.o"))
                    self.assertEqual((checkout / "work.txt").read_text(), "ordinary work\n")
                    self.assertEqual(work(checkout), expected)
                    self.assertTrue((checkout / ".git/HEAD").is_file())
                    self.assertFalse(os.path.lexists(checkout / ".git/source-only"))
                if warn:
                    self.assertTrue(any("WARN" in line and "flaky.o" in line
                                        for line in self.logs), self.logs)
                else:
                    self.assertEqual(self.logs, [])
                self.assertEqual((os.listdir(self.round), work(repo, exact=True)), ([], before))

    def test_full_disk_aborts_review_and_a_retry_gets_the_whole_copy(self):
        repo = self.make_repo()
        before = work(repo, exact=True)
        out, tool = self.round / "reviewer", repo / "bin/tool.sh"
        copyfile = shutil.copyfile

        for code in (errno.ENOSPC, errno.EDQUOT):
            def partial(src, dst, *args, **kwargs):
                if Path(src) == tool:
                    Path(dst).write_bytes(b"partial")
                    raise OSError(code, os.strerror(code))
                return copyfile(src, dst, *args, **kwargs)

            with self.subTest(code=code), patch.object(shutil, "copyfile", partial):
                with self.assertRaises(config.Error) as raised:
                    with gitcall.reviewer_checkout(repo, out, self.logs.append, self.fail,
                                                   log_allocation=True):
                        self.fail("review started with an incomplete checkout")
                self.assertEqual(self.logs, [])
                self.assertEqual(raised.exception.__cause__.errno, code)
                self.assertIn(str(tool), str(raised.exception))
                self.assertEqual((os.listdir(self.round), work(repo, exact=True)), ([], before))

        with gitcall.reviewer_checkout(repo, out, self.logs.append) as checkout:
            self.assertEqual(work(checkout), work(repo))

    def test_review_respects_only_the_source_index_lock(self):
        repo = self.make_repo()
        owner = self.root / "owner"
        gitcall.git(self.root, "clone", "-q", str(repo), str(owner))
        out = self.round / "reviewer"
        lock = repo / ".git/index.lock"
        lock.write_bytes(b"in progress")
        with patch.dict(os.environ, GIT_INDEX_FILE=str(owner / ".git/index")):
            with self.assertRaisesRegex(config.Error, r"index\.lock"):
                with gitcall.reviewer_checkout(repo, out, self.logs.append):
                    self.fail("review started with a locked index")
            self.assertEqual(lock.read_bytes(), b"in progress")
            lock.rename(owner / ".git/index.lock")
            with gitcall.reviewer_checkout(repo, out, self.logs.append) as copy:
                self.assertEqual(work(copy), work(repo))

    def test_disposable_indexes_belong_to_the_reviewing_run(self):
        repo = self.make_repo()
        runs = self.root.resolve() / "runs"
        run = runs / "fix-api"
        git, indexes = gitcall.git, set()
        maker = {"pid": 42, "process_identity": {"boot": "boot", "ticks": 5}}
        self.enterContext(patch.object(record, "process_owner", return_value=maker))

        def watch(wt, command, *args, **kwargs):
            name = (kwargs.get("env") or {}).get("GIT_INDEX_FILE")
            if command == "write-tree" and name:
                folder = Path(name).parent
                self.assertEqual(folder.parent, run)
                self.assertEqual(json.loads((folder / record.SCRATCH).read_text()), maker)
                indexes.add(folder)
            return git(wt, command, *args, **kwargs)

        with patch.object(config, "RUNS", runs), patch.object(gitcall, "git", watch):
            out = run / "round-1" / "reviewer"
            with gitcall.reviewer_checkout(repo, out, self.logs.append) as copy:
                self.assertEqual(len(indexes), 2)
                self.assertEqual(sum(p.exists() for p in indexes), 1)
                self.assertFalse(any(copy.rglob(record.SCRATCH)))
            self.assertFalse(any(p.exists() for p in indexes))

    def test_same_round_retry_cleans_interrupted_checkout_without_following_links(self):
        repo = self.make_repo()
        before_repo, expected = work(repo, exact=True), work(repo)
        scratch = self.round / "scratch"
        scratch.mkdir()
        (scratch / "keep.txt").write_text("adjacent scratch\n")
        scratch.chmod(0o555)
        self.addCleanup(scratch.chmod, 0o755)
        out_dir = self.round / "reviewer"
        out_dir.mkdir()
        (out_dir / "final.md").write_text("prior output\n")
        before_scratch, before_out = tree(scratch), tree(out_dir)
        stale = self.round / "review-checkout"
        (stale / "stale/old").mkdir(parents=True)
        (stale / "stale/old/leftover.txt").write_text("stale\n")
        (stale / "repo-link").symlink_to(repo)
        (stale / "scratch-link").symlink_to(scratch)
        os.link(repo / "work.txt", stale / "hard.txt")

        with gitcall.reviewer_checkout(repo, out_dir, self.logs.append) as checkout:
            self.assertEqual(checkout, stale)
            for gone in ("stale", "repo-link", "scratch-link", "hard.txt"):
                self.assertFalse(os.path.lexists(checkout / gone))
            self.assertEqual(work(checkout), expected)
            self.assertEqual((scratch.stat().st_mode & 0o777, tree(scratch), tree(out_dir),
                              work(repo, exact=True)),
                             (0o555, before_scratch, before_out, before_repo))
        self.assertEqual((sorted(os.listdir(self.round)), self.logs, scratch.stat().st_mode & 0o777,
                          tree(scratch), tree(out_dir), work(repo, exact=True)),
                         (["reviewer", "scratch"], [], 0o555,
                          before_scratch, before_out, before_repo))

    def test_independent_reviews_use_distinct_round_directories(self):
        repo = self.make_repo()
        expected, before = work(repo), work(repo, exact=True)
        other_round = self.root / "round-2"
        other_round.mkdir()

        with gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append) as first:
            (first / "note.txt").write_text("round one edit\n")
            first_state = work(first, exact=True)
            with gitcall.reviewer_checkout(repo, other_round / "reviewer",
                                           self.logs.append) as second:
                self.assertEqual(second, other_round / "review-checkout")
                self.assertNotEqual(second, first)
                self.assertEqual((work(second), work(first, exact=True), work(repo, exact=True)),
                                 (expected, first_state, before))
            self.assertEqual((os.listdir(other_round), work(first, exact=True)), ([], first_state))
        self.assertEqual((os.listdir(self.round), work(repo, exact=True)),
                         (["reviewer-changes.patch"], before))

    def test_a_reviewers_edits_are_what_its_copy_did_not_begin_with(self):
        repo = self.make_repo()
        gitcall.git(repo, "clone", "-q", ".", "inner")
        (repo / "inner/build.out").write_text("made by a suite\n")
        (repo / "work.txt").write_text("draft\n")
        settings = self.root / "gitconfig"      # git then takes what it once read for unchanged
        settings.write_text("[core]\n\tignoreStat = true\n")
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(settings)), \
                gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append) as copy:
            self.assertEqual(gitcall.reviewer_edits(copy), [])      # no link, nested repository or its output
            (copy / ".git/info/exclude").write_text("*.log\n")
            (copy / "suite.log").write_text("made by a suite\n")
            gitcall.git(copy, "add", "-f", "suite.log")
            (copy / "inner/build.out").unlink()
            (copy / "bin/tool.sh").unlink()
            gitcall.git(copy, "restore", "bin/tool.sh")
            self.assertEqual(gitcall.reviewer_edits(copy), [])
            (copy / "rel.link").unlink()
            gitcall.git(copy, "update-index", "--skip-worktree", "work.txt")
            for name in ("work.txt", "note.txt"):
                (copy / name).write_text("round one edit\n")
            self.assertEqual(gitcall.reviewer_edits(copy), ["rel.link", "work.txt", "note.txt"])
            gitcall.git(copy, "add", "note.txt")
            gitcall.git(copy, "-c", "user.name=Reviewer", "-c", "user.email=reviewer@example.invalid",
                        "commit", "-qm", "Keep a draft")
            self.assertEqual(gitcall.reviewer_edits(copy), ["rel.link", "work.txt", "note.txt"])
            (copy / "work.txt").write_text("draft\n")
            (copy / "note.txt").unlink()
            (copy / "rel.link").symlink_to(os.readlink(repo / "rel.link"))
            self.assertEqual(gitcall.reviewer_edits(copy), [])

    def test_an_empty_first_look_still_detects_a_new_file(self):
        repo = self.make_repo()
        gitcall.git(repo, "rm", "-qr", ".")
        (repo / "rel.link").unlink()
        with gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append) as copy:
            self.assertEqual(gitcall.reviewer_edits(copy), [])
            (copy / "probe.py").touch()
            self.assertEqual(gitcall.reviewer_edits(copy), ["probe.py"])

    def test_the_box_can_hide_the_repository_the_copy_borrows_from(self):
        repo = self.make_repo()
        (repo / ".gitattributes").write_text("*.bat text eol=crlf\n")
        (repo / "run.bat").write_bytes(b"echo one\n")
        os.utime(repo / "run.bat", (1_700_000_000,) * 2)
        gitcall.git(repo, "add", ".gitattributes", "run.bat")
        gitcall.git(repo, "commit", "-qm", "Add a script")
        with gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append) as copy:
            script = copy / "run.bat"
            script.write_bytes(b"echo two\n")
            gitcall.git(copy, "restore", "run.bat")
            self.assertEqual(script.read_bytes(), b"echo one\r\n")
            hidden = repo.rename(self.root / "hidden")
            try:
                self.assertEqual(gitcall.reviewer_edits(copy), [])
                script.write_bytes(b"echo two\n")
                self.assertEqual(gitcall.reviewer_edits(copy), ["run.bat"])
                script.write_bytes(b"echo one\n")
                self.assertEqual(gitcall.reviewer_edits(copy), [])
            finally:
                hidden.rename(repo)

    def test_partial_cleanup_handles_transient_and_permanent_unlink_errors(self):
        repo = self.make_repo()
        (repo / "build").mkdir()
        artifact = repo / "build/flaky.o"
        artifact.write_bytes(b"transient object\n")
        before = work(repo, exact=True)
        partial = self.round / "review-checkout/build/flaky.o"
        real_copyfile, real_unlink = shutil.copyfile, os.unlink

        def partial_failure(src, dst, *args, **kwargs):
            if Path(src) == artifact:
                Path(dst).write_bytes(b"partial")
                raise OSError(errno.EIO, "copy I/O error", str(src))
            return real_copyfile(src, dst, *args, **kwargs)

        failures = [1]

        def flaky_unlink(path, *args, **kwargs):
            if Path(path) == partial and failures[0]:
                failures[0] -= 1
                raise OSError(errno.ESTALE, os.strerror(errno.ESTALE), str(path))
            return real_unlink(path, *args, **kwargs)

        with patch.object(shutil, "copyfile", partial_failure), \
                patch.object(os, "unlink", flaky_unlink), \
                gitcall.reviewer_checkout(repo, self.round / "reviewer",
                                          self.logs.append) as checkout:
            self.assertFalse(os.path.lexists(checkout / "build/flaky.o"))
            self.assertEqual((checkout / "work.txt").read_text(), "ordinary work\n")
        self.assertTrue(any("WARN" in line and "copy I/O error" in line
                            for line in self.logs), self.logs)

        failures[0] = 2
        with patch.object(shutil, "copyfile", partial_failure), \
                patch.object(os, "unlink", flaky_unlink), \
                self.assertRaises(config.Error):
            with gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append):
                self.fail("partial checkout must not be yielded when unlink fails")
        self.assertEqual((os.listdir(self.round), work(repo, exact=True)), ([], before))

    def test_unlistable_directory_remains_present_for_relative_links(self):
        repo = self.make_repo()
        spool = repo / "spool"
        spool.mkdir(mode=0o300)
        self.addCleanup(spool.chmod, 0o700)
        (repo / "build-output").symlink_to("spool")
        real_scandir = os.scandir

        def deny_spool(path):
            if not isinstance(path, int) and Path(path) == spool:
                raise PermissionError(errno.EACCES, "permission denied", str(spool))
            return real_scandir(path)

        with patch.object(os, "scandir", deny_spool), \
                gitcall.reviewer_checkout(repo, self.round / "reviewer",
                                          self.logs.append) as checkout:
            self.assertTrue((checkout / "spool").is_dir())
            self.assertEqual(os.readlink(checkout / "build-output"), "spool")
            (checkout / "build-output/result.txt").write_text("ok\n")
        self.assertTrue(any("WARN" in line and str(spool) in line for line in self.logs), self.logs)

    def test_overlong_destination_path_is_skipped_without_aborting_review(self):
        repo = self.make_repo()
        handoff = self.round / "review-checkout"
        limit = os.pathconf(self.root, "PC_PATH_MAX")
        depth = (limit - len(os.fsencode(handoff)) - 16) // 201
        nested = Path(*(["d" * 200] * depth))
        name_len = limit - len(os.fsencode(handoff / nested)) - 1
        artifact = nested / ("o" * (name_len - 2) + ".o")
        (repo / nested).mkdir(parents=True)
        (repo / artifact).write_bytes(b"overlong untracked build data")

        with gitcall.reviewer_checkout(repo, self.round / "reviewer",
                                       self.logs.append) as checkout:
            self.assertEqual((checkout / "work.txt").read_text(), "ordinary work\n")
            self.assertTrue((checkout / nested).is_dir())
            self.assertEqual(os.listdir(checkout / nested), [])
        self.assertTrue(any("WARN skipped " in line and str(repo / artifact) in line
                            for line in self.logs), self.logs)

    def test_inherited_checkout_vars_keep_the_review_copy_isolated(self):
        repo = self.make_repo()
        head = gitcall.git(repo, "rev-parse", "HEAD")
        gitcall.git(repo, "update-ref", "refs/remotes/origin/main", head)
        gitcall.git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        (repo / ".git/info/exclude").write_text("*.ignored\n")
        (repo / "staged.txt").write_text("staged v1\n")
        gitcall.git(repo, "add", "staged.txt")
        (repo / "staged.txt").write_text("staged v2\n")
        (repo / "draft.txt").write_text("intent to add\n")
        gitcall.git(repo, "add", "-N", "draft.txt")
        (repo / "work.txt").write_text("unstaged edit\n")
        owner = self.root / "owner"
        gitcall.git(self.root, "clone", "-q", str(repo), str(owner))
        (owner / "owner.txt").write_text("owner staged\n")
        gitcall.git(owner, "add", "owner.txt")
        repo_cached = gitcall.git(repo, "diff", "--cached", "--raw", "--full-index", "-z",
                                  decode=bytes)
        before_repo = (work(repo, exact=True), head, (repo / ".git/index").read_bytes(),
                       gitcall.git(repo, "for-each-ref"))
        before_owner = (work(owner, exact=True), gitcall.git(owner, "remote"),
                        gitcall.git(owner, "rev-parse", "HEAD"),
                        (owner / ".git/index").read_bytes(), (owner / ".git/config").read_bytes(),
                        gitcall.git(owner, "for-each-ref"))
        cases = (
            {"GIT_DIR": str(owner / ".git"), "GIT_COMMON_DIR": str(owner / ".git"),
             "GIT_WORK_TREE": str(owner), "GIT_IMPLICIT_WORK_TREE": "1",
             "GIT_INDEX_FILE": str(owner / ".git/index"), "GIT_PREFIX": "sub/",
             "GIT_CONFIG": str(owner / ".git/config"),
             "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.name",
             "GIT_CONFIG_VALUE_0": "Caller Name"},
            {"GIT_DIR": str(owner / ".git")},
        )
        for env in cases:
            with self.subTest(keys=tuple(env)):
                patch_file = self.round / "reviewer-changes.patch"
                patch_file.unlink(missing_ok=True)
                with patch.dict(os.environ, env):
                    before_env = {k: os.environ[k] for k in env}
                    with gitcall.reviewer_checkout(repo, self.round / "reviewer",
                                                   self.logs.append, log_allocation=True) as copy:
                        ce = {**gitcall._worktree_env(copy), "GIT_CONFIG": None}
                        self.assertEqual(copy, self.round / "review-checkout")
                        self.assertEqual(gitcall.git(copy, "rev-parse", "HEAD", env=ce), head)
                        self.assertEqual(gitcall.git(copy, "diff", "--cached", "--raw",
                                                     "--full-index", "-z", env=ce, decode=bytes),
                                         repo_cached)
                        self.assertEqual(gitcall.git(copy, "symbolic-ref",
                                                     "refs/remotes/origin/HEAD", env=ce),
                                         "refs/remotes/origin/main")
                        self.assertEqual((copy / ".git/info/exclude").read_text(), "*.ignored\n")
                        if "GIT_CONFIG_COUNT" in env:
                            self.assertEqual(gitcall.git(copy, "config", "--get", "user.name",
                                                         env=ce), "Caller Name")
                        (copy / "review-note").write_text("private\n")
                        gitcall.git(copy, "add", "review-note", env=ce)
                    self.assertEqual({k: os.environ[k] for k in env}, before_env)
                self.assertIn("review-note", patch_file.read_text())
                self.assertEqual((work(repo, exact=True), gitcall.git(repo, "rev-parse", "HEAD"),
                                  (repo / ".git/index").read_bytes(),
                                  gitcall.git(repo, "for-each-ref")), before_repo)
                self.assertEqual((work(owner, exact=True), gitcall.git(owner, "remote"),
                                  gitcall.git(owner, "rev-parse", "HEAD"),
                                  (owner / ".git/index").read_bytes(),
                                  (owner / ".git/config").read_bytes(),
                                  gitcall.git(owner, "for-each-ref")), before_owner)
        plain, sub = self.root / "plain", repo / "plain-sub"
        plain.mkdir()
        sub.mkdir()
        for ws in (plain, sub):
            for wt_val in (owner, ws):
                with patch.object(host, "disk_use", side_effect=AssertionError), \
                        patch.dict(os.environ, GIT_DIR=str(owner / ".git"), GIT_WORK_TREE=str(wt_val),
                                   GIT_INDEX_FILE=str(owner / ".git/index")):
                    with gitcall.reviewer_checkout(ws, self.round / "plain-out" / "reviewer",
                                                   self.logs.append, self.fail) as got:
                        self.assertEqual(got, ws.resolve())
                    self.assertFalse((self.round / "plain-out" / "review-checkout").exists())

    @unittest.skipUnless(boxable(RO_BOX), "no bwrap for read-only source mount")
    def test_readonly_source_borrows_clean_blobs_and_captures_edits(self):
        src = self.make_repo()
        for n in range(12):
            (src / f"tracked-{n}").write_bytes(os.urandom(4096))
        (src / ".agents").mkdir()
        (src / "AGENTS.md").write_text("AGENTS text\n")
        (src / "CLAUDE.md").write_text("CLAUDE text\n")
        (src / ".agents/rule.md").write_text("rule text\n")
        (src / "clock-ahead.txt").write_text("clock-ahead text\n")
        (src / "dirty.txt").write_text("base\n")
        (src / "masked.md").write_text("branch rules\n")
        (src / "secret.txt").write_text("secret\n")
        ahead = time.time() + 3600
        os.utime(src / "clock-ahead.txt", (ahead, ahead))
        for args in (("add", "."), ("commit", "-qm", "files"), ("repack", "-qad")):
            gitcall.git(src, *args)
        os.utime(src / "clock-ahead.txt", (ahead, ahead))

        child = """import os, sys
from pathlib import Path
from agentkit import gitcall
src, root, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
head = gitcall.git(src, "rev-parse", "HEAD")
out, logs = root / "round-1" / "reviewer", []
def blobs(ready):
    return [gitcall.git(ready, "cat-file", "blob", x.parent.name + x.name)
            for x in (ready / ".git/objects").glob("??/*")
            if gitcall.git(ready, "cat-file", "-t", x.parent.name + x.name) == "blob"]
def prepare(copy):
    assert gitcall.base_rules(copy, ["AGENTS.md", "CLAUDE.md", ".agents"], head) == []
    if mode == "dirty":
        (copy / "masked.md").write_text("base rules\\n")
        if os.geteuid() != 0:
            (copy / "secret.txt").chmod(0)
def edit_same_size(path, text):
    st = path.stat()
    raw = text.encode()
    assert len(raw) == st.st_size
    with path.open("r+b") as file:
        file.write(raw)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
with gitcall.reviewer_checkout(src, out, logs.append, prepare) as ready:
    found = sorted(blobs(ready))
    assert gitcall.git(ready, "diff", "--cached", "--name-only") == ("work.txt" if mode == "dirty" else "")
    assert (ready / "tracked-0").read_bytes() == (src / "tracked-0").read_bytes()
    if mode == "clean":
        assert not found, found
        (ready / "work.txt").write_text("private change\\n")
        edit_same_size(ready / "AGENTS.md", "AGENTS edit\\n")
        edit_same_size(ready / "clock-ahead.txt", "clock-ahead edit\\n")
    else:
        assert found == ["already dirty", "base rules", "untracked"], found
        if os.geteuid() != 0:
            assert any("WARN" in line and "secret.txt" in line for line in logs), logs
            (ready / "secret.txt").chmod(0o644)
        (ready / "work.txt").write_text("private change\\n")
        (ready / "dirty.txt").write_text("reviewer dirty\\n")
        (ready / "masked.md").write_text("reviewer rules\\n")
        (ready / "untracked.txt").write_text("reviewer untracked\\n")
        (ready / "staged.txt").write_text("reviewer staged\\n")
        gitcall.git(ready, "add", "staged.txt")
saved = (out.parent / "reviewer-changes.patch").read_text()
expected = ["+private change", "+AGENTS edit", "+clock-ahead edit"] if mode == "clean" else [
    "+private change", "-already dirty", "+reviewer dirty", "-base rules",
    "+reviewer rules", "-untracked", "+reviewer untracked", "+reviewer staged",
    *(["secret.txt"] if os.geteuid() != 0 else []),
]
for text in expected:
    assert text in saved, (text, saved)
assert "CLAUDE.md" not in saved and ".agents/rule.md" not in saved, saved
"""

        def run_ro(mode):
            root = self.root / f"writable-{mode}"
            root.mkdir()
            done = subprocess.run([
                *RO_BOX, "--bind", str(root), str(root), "--setenv", "HOME", str(root),
                "--setenv", "TMPDIR", str(root), "--setenv", "PYTHONPATH", str(REPO),
                "--setenv", "GIT_CONFIG_GLOBAL", os.devnull, "--setenv", "GIT_CONFIG_NOSYSTEM", "1",
                sys.executable, "-B", "-c", child, str(src), str(root), mode,
            ], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

        run_ro("clean")
        self.assertEqual((src / "work.txt").read_text(), "ordinary work\n")
        (src / "work.txt").write_text("staged work\n")
        gitcall.git(src, "add", "work.txt")
        (src / "work.txt").write_text("ordinary work\n")
        (src / "dirty.txt").write_text("already dirty\n")
        (src / "untracked.txt").write_text("untracked\n")
        run_ro("dirty")
        self.assertEqual((src / "dirty.txt").read_text(), "already dirty\n")

    def test_refresh_honors_cancellation_and_keeps_staged_changes(self):
        repo = self.make_repo()
        (repo / "work.txt").write_text("staged v1\n")
        gitcall.git(repo, "add", "work.txt")
        (repo / "work.txt").write_text("ordinary work\n")
        (repo / "staged.txt").write_text("staged new\n")
        gitcall.git(repo, "add", "staged.txt")
        (repo / "staged.txt").write_text("worktree new\n")
        before_index = (repo / ".git/index").read_bytes()
        expected_cached = gitcall.git(repo, "diff", "--cached", "--raw", "--full-index", "-z",
                                      decode=bytes)

        real_tool = gitcall.tool_run

        def stop_refresh(cmd, *args, **kwargs):
            if "update-index" in cmd and "--refresh" in cmd:
                return None, "", "killed"
            return real_tool(cmd, *args, **kwargs)

        with patch.object(gitcall, "tool_run", stop_refresh), \
                self.assertRaises(gitcall.Stopped):
            with gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append):
                self.fail("cancelled review started")
        self.assertEqual((repo / ".git/index").read_bytes(), before_index)
        self.assertEqual(os.listdir(self.round), [])

        with gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append) as copy:
            self.assertEqual(gitcall.git(copy, "diff", "--cached", "--raw", "--full-index", "-z",
                                         decode=bytes), expected_cached)
            (copy / "work.txt").write_text("reviewer edit\n")
            gitcall.git(copy, "reset", "-q", "HEAD", "--", "work.txt")
        saved = (self.round / "reviewer-changes.patch").read_text()
        self.assertIn("+reviewer edit", saved)
        self.assertIn("-staged v1", saved)
        self.assertEqual((repo / ".git/index").read_bytes(), before_index)


if __name__ == "__main__":
    unittest.main(verbosity=2)
