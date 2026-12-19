"""Hot run selection and branch reads construct Path objects only for opens and results."""

from contextlib import ExitStack, contextmanager
import errno, json, os, shutil, sys, unittest
from pathlib import Path, PurePath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, parsed, record

URL, OTHER = "https://github.com/acme/widget/pull/7", "https://github.com/acme/widget/pull/8"


@contextmanager
def count_paths():
    """Every Path constructed inside the block, across Python 3.11 and 3.13."""
    made, orig_new = [], Path.__new__
    # On Python 3.11, Path / str uses PurePath._make_child instead of Path.__new__.
    with patch.object(Path, "__new__", lambda cls, *a, **kw: (made.append(1), orig_new(cls, *a, **kw))[1]):
        _ = Path("/a") / "b"
    div_hits_new = len(made) == 2
    made.clear()
    with ExitStack() as stack:
        stack.enter_context(patch.object(
            Path, "__new__", lambda cls, *a, **kw: (made.append(obj := orig_new(cls, *a, **kw)), obj)[1]))
        if not div_hits_new:
            orig_child = PurePath._make_child
            stack.enter_context(patch.object(
                PurePath, "_make_child", lambda self, args: (made.append(obj := orig_child(self, args)), obj)[1]))
        yield made


@contextmanager
def parses():
    """Record Path.open calls on run.json without calling path.parent (which builds a Path)."""
    original, names = Path.open, []
    def opening(path, mode="r", *a, **kw):
        if path.name == "run.json" and "r" in mode:
            names.append(os.path.basename(os.path.dirname(os.fspath(path))))
        return original(path, mode, *a, **kw)
    with patch.object(Path, "open", opening):
        yield names


def complete_matching(want, *, exclude=None):
    excluded = Path(exclude).name if exclude is not None else None
    return [(d, s) for d in record.run_dirs() if (excluded is None or d.name != excluded)
            and (s := record.read_state(d)) is not None and want(s)]


def complete_branches(repo):
    return {s["branch"] for d in record.run_dirs() if (s := record.read_state(d)) is not None
            and s.get("repo") == str(repo) and isinstance(s.get("branch"), str)}


class SelectPaths(Sandbox):
    def setUp(self):
        super().setUp()
        for ctx in (patch.dict(parsed._KEPT, clear=True), patch.object(parsed, "FRESH", 0)):
            self.stack.enter_context(ctx)
        self.repo = str(self.root / "acme")
        self.want = lambda s: s.get("state") == "running" and s.get("pr") == URL

    def put(self, directory, *, state="pass", pr=OTHER, branch=None, repo=None, same_mtime=False, raw=None, **extra):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        path, temp = directory / "run.json", directory / "next.json"
        before = path.stat() if same_mtime and path.exists() else None
        payload = raw if raw is not None else json.dumps({
            "run_id": directory.name, "state": state, "pr": pr,
            "repo": self.repo if repo is None else str(repo),
            "branch": f"ak/{directory.name}" if branch is None else branch, **extra})
        temp.write_bytes(payload) if isinstance(payload, bytes) else temp.write_text(payload)
        temp.replace(path)
        if before is not None:
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return directory, path

    def non_utf8_dir(self, suffix):
        return Path(os.fsdecode(os.path.join(os.fsencode(config.RUNS), suffix)))

    def assert_same_as_complete(self, *, exclude=None):
        got_dirs = record.run_dirs()
        self.assertTrue(all(isinstance(d, Path) for d in got_dirs))
        self.assertEqual(got_dirs, [Path(p) for p in record.run_paths(config.RUNS)])
        self.assertEqual(list(record.matching(self.want, exclude=exclude)), complete_matching(self.want, exclude=exclude))
        self.assertEqual(record.unended(), complete_matching(lambda s: s.get("state") not in record.ENDED))
        self.assertEqual(record.branches(self.repo), complete_branches(self.repo))

    def test_warm_selection_builds_paths_only_for_returned_matches_and_branches_none(self):
        old_paths = [self.put(config.RUNS / f"20261101-{n:02}-old",
                              repo=self.root / f"other-{n}", notes="x" * 2000)[1] for n in range(40)]
        self.put(config.RUNS / "20261219 0050 old spaces", branch="ak/old-spaces")
        self.put(self.non_utf8_dir(b"20261219-old-\xfe"), branch="ak/old-nonutf8")
        spaced, _ = self.put(config.RUNS / "20261219 0100 with spaces", state="running", pr=URL, branch="ak/with-spaces", notes="space")
        non_utf8, _ = self.put(self.non_utf8_dir(b"20261219-match-\xff"), state="running", pr=URL, branch="ak/nonutf8", notes="bytes")
        ext_target = self.root / "ext-target"
        self.put(ext_target, state="running", pr=URL, branch="ak/sym", notes="sym")
        symlinked = config.RUNS / "20261219-0200-symlink"
        symlinked.symlink_to(ext_target)
        skip, skip_json = self.put(config.RUNS / "20261219-0300-skip", state="running", pr=URL, branch="ak/skip", notes="skip")
        expected_dirs = sorted([spaced, non_utf8, symlinked], key=os.fspath)

        dirs = record.run_dirs()
        self.assertTrue(all(isinstance(d, Path) for d in dirs) and len(dirs) == 46
                        and {spaced, non_utf8, symlinked, skip}.issubset(dirs))

        with parses() as opened, count_paths() as made:
            first = list(record.matching(self.want, exclude=skip))
        self.assertEqual(([d for d, _ in first], len(opened), len(made), skip.name in opened),
                         (expected_dirs, 45, 45 + len(expected_dirs), False))
        self.assertEqual(first, complete_matching(self.want, exclude=skip))
        self.assertEqual((parsed.kept(skip_json, record._state), parsed.kept(skip_json, record._named)), (None, None))
        compact_before = parsed.kept(old_paths[0], record._named)[1]
        for d in expected_dirs:
            self.assertIs(parsed.kept(os.path.join(os.fspath(d), "run.json"), record._state)[1], record.read_state(d, shared=True))

        # Repeated warm lookups build Paths only for returned matches, never unmatched or excluded.
        for excluded in (skip, str(skip), str(skip) + "/", skip.name):
            for _ in range(2):
                with parses() as opened, count_paths() as made:
                    again = list(record.matching(self.want, exclude=excluded))
                self.assertEqual((opened, made, again), ([], expected_dirs, first))
                self.assertTrue(all(a is b for (_, a), (_, b) in zip(again, first)))
        with parses() as opened, count_paths() as made:
            no_bytes = list(record.matching(self.want, exclude=str(non_utf8)))
        self.assertEqual((opened, made, [d for d, _ in no_bytes]),
                         ([skip.name], [spaced, symlinked, skip_json, skip], [spaced, symlinked, skip]))

        # Warm unended(), read_matching(), and branches() build zero Paths for unmatched records.
        for _ in range(2):
            with parses() as opened, count_paths() as made:
                unended = record.unended()
            self.assertEqual((opened, len(made)), ([], 4))
            self.assertEqual(unended, complete_matching(lambda s: s.get("state") not in record.ENDED))
        spaced_state, old_dir_str = record.read_state(spaced, shared=True), os.fspath(old_paths[0].parent)
        with parses() as opened, count_paths() as made:
            self.assertIs(record.read_matching(spaced, self.want), spaced_state)
            self.assertIsNone(record.read_matching(old_dir_str, self.want))
        self.assertEqual((opened, made), ([], []))
        self.assertIs(parsed.kept(old_paths[0], record._named)[1], compact_before)

        expected_branches = {"ak/old-spaces", "ak/old-nonutf8", "ak/with-spaces", "ak/nonutf8", "ak/sym", "ak/skip"}
        for _ in range(2):
            with parses() as opened, count_paths() as made:
                self.assertEqual(record.branches(self.repo), expected_branches)
            self.assertEqual((opened, made), ([], []))

        parsed._KEPT.clear()
        with parses() as opened, count_paths() as made:
            self.assertEqual(record.branches(self.repo), expected_branches)
        self.assertEqual((len(opened), len(made), [d for d in dirs if parsed.kept(d / "run.json", record._state)]), (46, 46, []))
        with parses() as opened, count_paths() as made:
            reselected = list(record.matching(self.want, exclude=skip))
        self.assertEqual(([d for d, _ in reselected], sorted(opened), len(made)),
                         (expected_dirs, sorted(d.name for d in expected_dirs), len(expected_dirs) * 2))

    def test_fresh_answers_and_ordering_across_edits_symlinks_unreadable_and_removal(self):
        old_dir, old_json = self.put(config.RUNS / "20261101-01-old", branch="ak/old", notes="aaaa")
        spaced, _ = self.put(config.RUNS / "20261219 01 spaced", state="running", pr=URL, branch="ak/s")
        non_utf8, _ = self.put(self.non_utf8_dir(b"20261219-02-\xff"), state="running", pr=URL, branch="ak/b")
        target_a, target_b = self.root / "sym-a", self.root / "sym-b"
        self.put(target_a, state="running", pr=URL, branch="ak/sym-a")
        self.put(target_b, state="pass", pr=OTHER, branch="ak/sym-b")
        symlinked = config.RUNS / "20261219-03-sym"
        symlinked.symlink_to(target_a)
        self.assert_same_as_complete(exclude=spaced)

        added, added_json = self.put(config.RUNS / "20261219-04-added", state="running", pr=URL, branch="ak/add")
        self.assert_same_as_complete(exclude=spaced)
        before_size = old_json.stat().st_size
        self.put(old_dir, state="running", pr=URL, branch="ak/old", notes="a", same_mtime=True)
        self.assertEqual(old_json.stat().st_size, before_size)
        self.assert_same_as_complete()
        self.put(old_dir, state="pass", pr=OTHER, branch="ak/old2", notes="bbbb", same_mtime=True)
        self.assert_same_as_complete()
        self.assertIsNone(parsed.kept(old_json, record._state))
        with parses() as opened, count_paths() as made:
            got = list(record.matching(self.want))
        self.assertEqual((opened, len(made)), ([], len(got)))

        # Symlinked directory repointed, broken, and restored stays fresh.
        symlinked.unlink()
        symlinked.symlink_to(target_b)
        self.assert_same_as_complete()
        shutil.rmtree(target_b)
        self.assert_same_as_complete()
        self.put(target_b, state="running", pr=URL, branch="ak/sym-b2")
        self.assert_same_as_complete()

        # Unreadable content and transient I/O errors skip cleanly and recover.
        for name, raw in (("20261219-05-bin", b"\xff\xfe"), ("20261219-06-torn", '{"state": '), ("20261219-07-list", "[]")):
            self.put(config.RUNS / name, raw=raw)
        (config.RUNS / "20261219-08-empty").mkdir()
        self.assert_same_as_complete()
        real_open, real_stat = Path.open, os.stat
        with patch.object(Path, "open", lambda p, *a, **k: (_ for _ in ()).throw(OSError(errno.EIO, "io"))
                          if p == added_json else real_open(p, *a, **k)):
            parsed.forget(added_json, record._state)
            self.assertNotIn(added, [d for d, _ in record.matching(self.want)])
        self.assertIn(added, [d for d, _ in record.matching(self.want)])
        with patch.object(os, "stat", lambda p, *a, **k: (_ for _ in ()).throw(OSError(errno.EIO, "io"))
                          if os.fspath(p) == os.fspath(added_json) else real_stat(p, *a, **k)):
            self.assertNotIn(added, [d for d, _ in record.matching(self.want)])
        self.assert_same_as_complete()

        added_json.unlink()
        shutil.rmtree(non_utf8)
        self.assert_same_as_complete()
        self.assertIsNone(parsed.kept(added_json, record._state))
        self.assertIsNone(record.read_matching(non_utf8, self.want))
        self.assertIsNone(parsed.kept(non_utf8 / "run.json", record._state))
        shutil.rmtree(config.RUNS)
        self.assertEqual((record.run_dirs(), list(record.matching(self.want)),
                          record.unended(), record.branches(self.repo)), ([], [], [], set()))

    def test_descriptor_validation_freshness_single_stat_and_one_scan_preserved(self):
        cold_dir, cold_json = self.put(config.RUNS / "20261219-01-cold", state="pass", branch="ak/cold")
        with patch.object(parsed, "FRESH", 10**9), patch.object(parsed.time, "time_ns", return_value=cold_json.stat().st_ctime_ns):
            for _ in range(2):
                with parses() as opened:
                    self.assertEqual((list(record.matching(self.want)), record.branches(self.repo)), ([], {"ak/cold"}))
                self.assertEqual(opened, [cold_dir.name, cold_dir.name])
            self.assertIsNone(parsed.kept(cold_json, record._named))

        sym_dir = config.RUNS / "20261219-02-link"
        sym_dir.mkdir()
        first, second, link = sym_dir / "a.json", sym_dir / "b.json", sym_dir / "run.json"
        first.write_text(json.dumps({"run_id": "a", "state": "pass", "repo": self.repo, "branch": "ak/a"}))
        second.write_text(json.dumps({"run_id": "b", "state": "running", "pr": URL, "repo": self.repo, "branch": "ak/b"}))
        link.symlink_to(first)
        point = lambda t: ((tmp := sym_dir / "tmp.link").symlink_to(t), tmp.replace(link))
        real_open = Path.open
        def swap_before_open(path, *a, **kw):
            if path != link:
                return real_open(path, *a, **kw)
            point(second)
            try:
                return real_open(path, *a, **kw)
            finally:
                point(first)
        with patch.object(Path, "open", swap_before_open):
            self.assertEqual([d for d, _ in record.matching(self.want)], [sym_dir])
        self.assertEqual((parsed.kept(link, record._state)[0], list(record.matching(self.want)), record.branches(self.repo)),
                         (parsed._stamp(second.stat()), [], {"ak/cold", "ak/a"}))

        stats, real_stat = [], os.stat
        with patch.object(record, "run_paths", wraps=record.run_paths) as scans, \
                patch.object(os, "stat", lambda p, *a, **k: (os.fspath(p).endswith("run.json") and stats.append(os.fspath(p)), real_stat(p, *a, **k))[1]), \
                parses() as opened, count_paths() as made:
            self.assertEqual((list(record.matching(self.want)), record.branches(self.repo)), ([], {"ak/cold", "ak/a"}))
        self.assertEqual((scans.call_count, opened, made, stats.count(os.fspath(cold_json))), (2, [], [], 2))


if __name__ == "__main__":
    unittest.main(verbosity=2)
