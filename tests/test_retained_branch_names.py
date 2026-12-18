"""A new worktree reserves the branch every retained run's record holds, ended runs' too, and keeps
no record whole doing it: in-process, counting the records it opens and those it keeps whole.
(Which name it picks against branches and origin: tests/test_suites_never_collide.py BranchNames.)
"""

import errno
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tracemalloc
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import parses
from agentkit import config, gitcall, parsed, record

UNRELATED = 200
BULK = 50_000            # characters of history each unrelated record carries


class RetainedBranchNames(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="retained-names-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # a temporary home, git's too, every record in it written long before: `parsed` keeps
        # what it reads
        for patcher in (patch.object(config, "HOME", self.root / "home"),
                        patch.dict(os.environ, {"HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
                                                "GIT_CONFIG_GLOBAL": os.devnull}),
                        patch.object(parsed, "FRESH", 0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        config.RUNS.mkdir(parents=True)
        self.repo = self.root / "acme"
        self.repo.mkdir()
        for args in (("init", "-q", "-b", "main"), ("config", "user.email", "fixture@localhost"),
                     ("config", "user.name", "fixture"),
                     ("commit", "-q", "--allow-empty", "-m", "seed")):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)
        for n in range(UNRELATED):
            self.receipt(f"other-{n:03}", f"ak/fix-api-{n}", repo=self.root / f"other-{n}",
                         notes="x" * BULK)

    def receipt(self, name, branch, repo=None, **extra):
        """A run's record as its loop writes it, an ended run's."""
        directory = config.RUNS / name
        directory.mkdir(exist_ok=True)
        record.save_state(directory, {"run_id": name, "state": "pass", "branch": branch,
                                      "repo": str(repo or self.repo), **extra})
        return directory / "run.json"

    def whole(self):
        """How many records this process keeps whole."""
        return sum(parsed.kept(directory / "run.json", record._state) is not None
                   for directory in record.run_dirs())

    def test_a_cold_look_keeps_no_record_whole_and_a_look_again_opens_none(self):
        self.receipt("mine", "ak/fix-api")
        text = sum((directory / "run.json").stat().st_size for directory in record.run_dirs())
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with parses() as names:
            self.assertEqual(record.branches(self.repo), {"ak/fix-api"})
        _, peak = tracemalloc.get_traced_memory()
        self.assertEqual(len(names), UNRELATED + 1)
        self.assertEqual(self.whole(), 0)
        # one record parsed at a time: never all of them at once
        self.assertLess(peak, text / 10)
        with parses() as names:
            self.assertEqual(record.branches(self.repo), {"ak/fix-api"})
        self.assertEqual((names, self.whole()), ([], 0))

    def test_a_record_that_failed_to_read_is_read_again(self):
        mine = self.receipt("mine", "ak/fix-api")
        opening = Path.open

        def failing(path, *args, **kwargs):
            if path == mine:
                raise OSError(errno.EIO, "temporary read failure")
            return opening(path, *args, **kwargs)

        with patch.object(Path, "open", failing):
            self.assertEqual(record.branches(self.repo), set())
        self.assertEqual(record.branches(self.repo), {"ak/fix-api"})

    def test_a_symlink_switch_stamps_the_opened_target_not_the_initial_stat(self):
        run = config.RUNS / "fix-api"
        run.mkdir()
        first, second = run / "a.json", run / "b.json"
        first.write_text(json.dumps({"repo": str(self.repo), "branch": "ak/fix-api",
                                     "state": "pass"}))
        second.write_text(json.dumps({"repo": str(self.repo), "branch": "ak/fix-api-2",
                                      "state": "pass"}))
        path = run / "run.json"
        path.symlink_to(first)
        self.addCleanup(parsed.forget, path, record._named)

        def switch(target):
            link = run / "run.link"
            link.symlink_to(target)
            link.replace(path)

        real_open = Path.open

        def switch_before_open(name, *args, **kwargs):
            if name != path:
                return real_open(name, *args, **kwargs)
            switch(second)
            try:
                return real_open(name, *args, **kwargs)
            finally:
                switch(first)

        with patch.object(Path, "open", switch_before_open):
            self.assertEqual(record.branches(self.repo), {"ak/fix-api-2"})
        self.assertEqual(path.resolve(), first)
        self.assertEqual(parsed.kept(path, record._named)[0], parsed._stamp(second.stat()))
        self.assertEqual(record.branches(self.repo), {"ak/fix-api"})
        with parses() as names:
            self.assertEqual(record.branches(self.repo), {"ak/fix-api"})
        self.assertEqual(names, [])

        # A switch after open keeps the opened target's stamp, so the next scan sees the new one.
        parsed.forget(path, record._named)

        def switch_after_open(name, *args, **kwargs):
            source = real_open(name, *args, **kwargs)
            if name == path:
                switch(second)
            return source

        with patch.object(Path, "open", switch_after_open):
            self.assertEqual(record.branches(self.repo), {"ak/fix-api"})
        self.assertEqual(parsed.kept(path, record._named)[0], parsed._stamp(first.stat()))
        self.assertEqual(record.branches(self.repo), {"ak/fix-api-2"})

    def test_an_in_place_rewrite_cannot_cache_an_old_branch_under_the_new_stamp(self):
        run = config.RUNS / "retained"
        run.mkdir()
        target = run / "retained.json"
        receipt = run / "run.json"
        receipt.symlink_to(target)
        self.addCleanup(parsed.forget, receipt, record._named)

        def write(branch):
            target.write_text(json.dumps({"repo": str(self.repo), "branch": branch,
                                          "state": "pass"}))

        write("ak/fix-api-2")
        old_info = target.stat()
        clock = types.SimpleNamespace(time_ns=lambda: old_info.st_ctime_ns + 10**9)
        real_parse, rewritten = record._parsed, []

        def parse_after_rewrite(text):
            if not rewritten:
                write("ak/fix-api")
                os.utime(target, ns=(old_info.st_atime_ns, old_info.st_mtime_ns + 10**9))
                info = target.stat()
                self.assertEqual(old_info.st_ino, info.st_ino)
                self.assertNotEqual(old_info.st_mtime_ns, info.st_mtime_ns)
                rewritten.append(True)
                clock.time_ns = lambda: info.st_ctime_ns + 10**9
            return real_parse(text)

        head = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        with patch.object(parsed, "FRESH", 10**9), patch.object(parsed, "time", clock), \
                patch.object(record, "_parsed", parse_after_rewrite):
            _, branch = gitcall.make_worktree(self.repo, "new", "fix-api", head)
        self.assertTrue(rewritten)
        self.assertEqual(branch, "ak/fix-api-2")

        # An in-place rewrite during the read itself leaves nothing cached.
        parsed.forget(receipt, record._named)
        real_open, mutated = Path.open, []

        def rewrite_during_read(name, *args, **kwargs):
            source = real_open(name, *args, **kwargs)
            if name != receipt or mutated:
                return source

            class Rewriting:
                def __enter__(self_inner):
                    source.__enter__()
                    return self_inner

                def __exit__(self_inner, *exc):
                    return source.__exit__(*exc)

                def fileno(self_inner):
                    return source.fileno()

                def read(self_inner, *rargs, **rkwargs):
                    data = source.read(*rargs, **rkwargs)
                    mutated.append(True)
                    before = target.stat()
                    write("ak/fix-api-9")
                    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns + 10**9))
                    return data

            return Rewriting()

        with patch.object(Path, "open", rewrite_during_read):
            self.assertEqual(record.branches(self.repo), {"ak/fix-api"})
        self.assertIsNone(parsed.kept(receipt, record._named))
        self.assertEqual(record.branches(self.repo), {"ak/fix-api-9"})

    def test_invalid_utf8_record_is_skipped_without_failing_the_scan(self):
        self.receipt("mine", "ak/fix-api")
        corrupt = config.RUNS / "corrupt"
        corrupt.mkdir()
        (corrupt / "run.json").write_bytes(b"\xff\xfe")
        # a branch that is no name, read compact or kept whole, reserves none and stops no other
        self.receipt("listed", ["ak/fix-api-2"])
        record.read_state(self.receipt("keyed", {"name": "ak/fix-api-3"}).parent, shared=True)
        self.assertEqual(record.branches(self.repo), {"ak/fix-api"})

    def test_a_record_kept_whole_answers_for_itself_only_while_unchanged(self):
        mine = self.receipt("mine", "ak/fix-api")
        record.read_state(mine.parent, shared=True)        # another reader in this process
        for _ in range(2):
            with parses() as names:
                self.assertEqual(record.branches(self.repo), {"ak/fix-api"})
            self.assertNotIn("mine", names)
            self.assertEqual(self.whole(), 1)
        # replaced since: read for its names alone, and what is kept whole stays as it was
        self.receipt("mine", "ak/fix-api-7", notes="x" * BULK)
        self.assertEqual(record.branches(self.repo), {"ak/fix-api-7"})
        self.assertEqual(parsed.kept(mine, record._state)[1]["branch"], "ak/fix-api")

    def test_the_lock_opens_only_what_changed_after_the_look_before_it(self):
        removed = self.receipt("removed", "ak/fix-api-3")
        replaced = self.receipt("replaced", "ak/fix-api-4")
        (config.RUNS / "torn").mkdir()
        (config.RUNS / "torn/run.json").write_text('{"branch": "ak/fix-api-3", ')
        head = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        locked = []

        def flock(fd, operation):
            if not locked:
                # between the look and the refs lock, the first one taken: a receipt replaced as
                # large, its mtime put back, one removed and a new one
                before = replaced.stat()
                self.receipt("replaced", "ak/fix-api-2")
                self.assertEqual(replaced.stat().st_size, before.st_size)
                os.utime(replaced, ns=(before.st_atime_ns, before.st_mtime_ns))
                removed.unlink()
                self.receipt("new", "ak/fix-api")
            fcntl.flock(fd, operation)
            locked.append(len(names))

        lock = types.SimpleNamespace(**{**vars(fcntl), "flock": flock})
        with parses() as names, patch.object(gitcall, "fcntl", lock):
            wt, branch = gitcall.make_worktree(self.repo, "run-1", "fix-api", head)
        # the new record's name and the replacement's are taken, the removed one's free and the
        # torn one's never held; only the new and the replaced are opened under the lock
        self.assertEqual(branch, "ak/fix-api-3")
        self.assertEqual(sorted(names[locked[0]:]), ["new", "replaced"])
        self.assertEqual(self.whole(), 0)
        self.assertEqual(subprocess.run(["git", "-C", str(wt), "branch", "--show-current"],
                                        capture_output=True, text=True).stdout.strip(), branch)


if __name__ == "__main__":
    unittest.main(verbosity=2)
