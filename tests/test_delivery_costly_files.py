"""One average piece of costly files, identified in the tree the suite tested."""

import errno
import hashlib
import os
import select
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from fixtures.sandbox import Sandbox
from agentkit import gitcall, local_objects, record, suite_maintenance, verification_delta, verification_patterns
from agentkit.suite_maintenance import _blobs, expensive


class CostlyFiles(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "acme"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "a").mkdir()
        for name in ("z", "B", "b", "c", "d", ":foo?.sh", "a/[t].js", "a/t.js", " caf\xe9\u00a01 "):
            (self.repo / os.fsdecode(name.encode())).write_bytes(name.encode())
        (self.repo / ":foo?.sh").chmod(0o755)
        (self.repo / "link").symlink_to("z")
        self.git("add", ".")
        self.tree = self.git("write-tree")

    def git(self, *args):
        return gitcall.git(self.repo, *args)

    def row(self, name, seconds):
        return name, self.git("rev-parse", os.fsdecode(f"{self.tree}:{name}".encode())), seconds

    def batch(self, trees, names):
        digest = (hashlib.sha1 if len(self.tree) == 40 else hashlib.sha256)(b"tree 0\0")
        with local_objects.reader(self.repo, digest.name) as (git, _):
            return _blobs(git, digest.hexdigest(), trees, names)

    def test_same_spread_in_fewer_or_more_pieces_and_exact_name_breaks_ties(self):
        times = {"b": 3, "d": 2, "c": 2, "B": 3, "z": 4}
        first, second = self.row("z", 4), self.row("B", 3)
        with patch.object(subprocess, "run", wraps=subprocess.run) as lookup:
            self.assertEqual(expensive(self.repo, self.tree, (times, {}, 14, 2)), [first, second])
            lookup.assert_called_once()
            args = lookup.call_args.args[0]
            self.assertCountEqual(args[args.index("--") + 1:],
                                  [b":(top,literal)z", b":(top,literal)B",
                                   b":(top,exclude,literal)z/", b":(top,exclude,literal)B/"])
        self.assertEqual(expensive(self.repo, self.tree, (times, {}, 14, 4)), [first])

    def test_exact_decimal_cutoff_does_not_take_an_extra_tied_file(self):
        times = {"z": 6.6, "B": 3.3, "d": 0.1, "c": 0.1}
        report = times, {"b": (2, 9.9)}, 20.0, 2
        self.assertEqual(expensive(self.repo, self.tree, report),
                         [self.row("z", 6.6), self.row("B", 3.3), self.row("c", 0.1)])

    def test_repeats_count_only_towards_the_target_even_when_it_cannot_be_met(self):
        times = {"z": 4.5, "B": 2, "c": 1, "d": 0}
        rows = [self.row("z", 4.5), self.row("B", 2), self.row("c", 1)]
        for repeated, expected in ((5, rows[:2]), (20, rows)):
            report = times, {"b": (2, repeated)}, 7.5 + repeated, 2
            self.assertEqual(expensive(self.repo, self.tree, report), expected)

    def test_no_whole_file_to_look_up(self):
        skipped = ("", ".", "..", "/z", "./z", "a/../z", "a/./t.js", "a//t.js", "a/",
                   "z::case", "z#part", "a\0b", "b\n", "a\x7f", "b\x85", "d\udcff", "c\ufffd")
        times = {**dict.fromkeys(skipped, 1), "z": 0}
        with patch.object(subprocess, "run", wraps=subprocess.run) as lookup:
            self.assertEqual(expensive(self.repo, self.tree, (times, {}, len(skipped), 2)), [])
            lookup.assert_called_once()
            self.assertIn("-s", lookup.call_args.args[0])

    def test_literal_names_in_the_original_tree_despite_replacements_and_checkout_edits(self):
        times = {"a/[t].js": 5, ":foo?.sh": 4, " caf\xe9\u00a01 ": 3}
        expected = [self.row(*item) for item in times.items()]
        (self.repo / "a/[t].js").write_text("staged")
        (self.repo / ":foo?.sh").unlink()
        self.git("add", "-A")
        self.git("replace", self.tree, self.git("write-tree"))
        index = self.repo / ".git/index"
        before = index.read_bytes()
        with patch.dict(os.environ, GIT_GLOB_PATHSPECS="1", GIT_NOGLOB_PATHSPECS="1",
                        GIT_ICASE_PATHSPECS="1", GIT_LITERAL_PATHSPECS="1"):
            self.assertEqual(expensive(self.repo, self.tree, (times, {"c": (2, 12)}, 24, 2)), expected)
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual((self.repo / "a/[t].js").read_text(), "staged")
        self.assertFalse((self.repo / ":foo?.sh").exists())

    def test_one_lookup_answers_each_tree_with_its_exact_regular_files(self):
        names = ["z", "link", ":foo?.sh", "a/[t].js", " caf\xe9\u00a01 "]
        old = {name: self.row(name, 0)[1] for name in names if name != "link"}
        self.git("update-index", "--force-remove", "z")
        (self.repo / "a/[t].js").write_text("new")
        self.git("add", "a")
        new = self.git("write-tree")
        changed = {**old, "a/[t].js": self.git("rev-parse", f"{new}:a/[t].js")}
        del changed["z"]
        unrelated = self.git("rev-parse", f"{self.tree}:a")
        trees = [self.tree, new, unrelated]
        with patch.object(subprocess, "run", wraps=subprocess.run) as lookup:
            self.assertEqual(self.batch(trees, names), {self.tree: old, new: changed, unrelated: {}})
            lookup.assert_called_once()
        self.assertEqual(self.batch(trees, []), dict.fromkeys(trees, {}))
        self.assertEqual(self.batch(self.tree, iter(["z"])), {"z": old["z"]})

    def test_git_paths_are_utf8_even_with_an_ascii_filesystem_encoding(self):
        tests = [f"CostlyFiles.{name}" for name in (
            "test_literal_names_in_the_original_tree_despite_replacements_and_checkout_edits",
            "test_one_lookup_answers_each_tree_with_its_exact_regular_files")]
        subprocess.run([sys.executable, __file__, *tests], check=True, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env={**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0"})

    def test_files_outside_the_prefix_do_not_replace_unusable_entries(self):
        commit = gitcall.git(self.repo, "commit-tree", self.tree, "-m", "init", env=gitcall.STAMP)
        self.git("update-index", "--add", "--cacheinfo", "160000", commit, "project")
        tree = self.git("write-tree")
        (self.repo / "new").touch()
        times = {"link": 8, "new": 7, "a": 6, "project": 5, "z": 4}
        self.assertEqual(expensive(self.repo, tree, (times, {"b": (2, 22)}, 52, 2)), [])

    def test_a_directory_and_a_file_in_it_do_not_require_unrelated_subtrees(self):
        other = self.repo / "a/other"
        other.mkdir()
        (other / "file").touch()
        self.git("add", ".")
        self.tree = self.git("write-tree")
        oid = self.git("rev-parse", f"{self.tree}:a/other")
        (self.repo / ".git/objects" / oid[:2] / oid[2:]).unlink()
        times = {"a": 4, "a/t.js": 3, "z": 2, "z/missing": 1}
        self.assertEqual(expensive(self.repo, self.tree, (times, {"b": (2, 10)}, 20, 2)),
                         [self.row("a/t.js", 3), self.row("z", 2)])
        for path, expected in (("a/other", [self.row("z", 3)]), ("a/other/file", None)):
            report = {path: 4, "z": 3}, {"b": (2, 7)}, 14, 2
            self.assertEqual(expensive(self.repo, self.tree, report), expected)
        with patch.object(subprocess, "run", wraps=subprocess.run) as lookup:
            self.assertIsNone(self.batch([self.tree], ["a/other", "z"]))
            lookup.assert_called_once()

    def test_only_a_whole_answer_to_a_well_formed_request_proves_absence(self):
        width = len(self.tree)
        empty, a, b = self.git("hash-object", "-t", "tree", "/dev/null"), "a" * width, "b" * width
        for trees, names in (([a.upper()], []), ([a[:-1]], []), ([a, "b" * (40 if width == 64 else 64)], []),
                             ([a, a], []), ([a], ["z", "z"]), ([a], ["a", "a/t.js"]), ([a], ["a//t.js"])):
            with self.subTest(trees=trees, names=names), self.assertRaises(ValueError):
                _blobs(None, empty, trees, names)

        def head(tree):
            return f"{empty} {tree}\n".encode()

        def entry(path, mode=b"100644", oid=b"c"):
            return b":000000 %b %b %b A\0%b\0" % (mode, b"0" * width, oid * width, path)

        def answer(out, code=0):
            def git(*args, input):
                self.assertEqual(input, (head(a) + head(b)).upper())
                return subprocess.CompletedProcess(args, code, out, b"")
            return _blobs(git, empty, [a, b], ["z", "link"])

        whole = head(a) + entry(b"z") + entry(b"link", b"120000") + head(b)
        self.assertEqual(answer(whole), {a: {"z": "c" * width}, b: {}})
        self.assertIsNone(answer(whole, 1))
        for out in (whole.upper(), head(a) + entry(b"z") + head(b).upper(), head(a) + entry(b"z"),
                    head(b) + head(a), whole + head(b), whole + head("d" * width), entry(b"z") + whole,
                    head(a) + entry(b"Z") + head(b), head(a) + entry(b"z/x") + head(b),
                    head(a) + entry(b"link", b"120000") * 2 + head(b), head(a) + entry(b"z") * 2 + head(b),
                    whole.replace(b" A\0", b" M\0"), whole[:-1], head(a) + head(b) + entry(b"z")[:-1],
                    head(a) + entry(b"z", b"000000") + head(b), head(a) + entry(b"z", b"777777") + head(b),
                    head(a) + entry(b"z", oid=b"0") + head(b)):
            with self.subTest(out=out):
                self.assertIsNone(answer(out))

    def test_unavailable_evidence_never_fetches_the_tree(self):
        report = {"z": 2}, {}, 2, 2
        partial = self.root / "partial"
        self.git("init", "-q", str(partial))
        gitcall.git(partial, "remote", "add", "origin", str(self.repo))
        gitcall.git(partial, "config", "remote.origin.promisor", "true")
        self.assertIsNone(expensive(partial, self.tree, report))
        self.assertIsNone(expensive(self.repo, self.tree, None))
        for tree in (None, "HEAD", self.tree[:12], "--help"):
            self.assertIsNone(expensive(self.repo, tree, report))
        # Git skips a tree it cannot read without failing.
        self.assertIsNone(self.batch([self.tree, "f" * len(self.tree)], ["z"]))
        if len(self.tree) == 64:
            self.assertIsNone(expensive(self.repo, self.tree[:40], report))
        for failure in (subprocess.TimeoutExpired("git", 1), OSError(errno.E2BIG, "too many arguments")):
            with patch.object(subprocess, "run", side_effect=failure):
                self.assertIsNone(expensive(self.repo, self.tree, report))
                self.assertIsNone(self.batch([self.tree], ["z"]))

    def test_only_a_full_tree_id_identifies_a_sample_even_when_empty(self):
        commit = gitcall.git(self.repo, "commit-tree", self.tree, "-m", "init", env=gitcall.STAMP)
        gitcall.git(self.repo, "tag", "-a", "sample", self.tree, "-m", "tree", env=gitcall.STAMP)
        present = {"z": 2}, {}, 2, 2
        repeats = {}, {"z": (2, 4)}, 4, 2
        for tree, report, expected in (
                (commit, present, None), (self.git("rev-parse", "sample"), present, None),
                ("f" * len(self.tree), repeats, None), (self.tree, repeats, []),
                (self.tree.upper(), present, [self.row("z", 2)])):
            with self.subTest(tree=tree):
                self.assertEqual(expensive(self.repo, tree, report), expected)

        empty = {}
        for algorithm in ("sha1", "sha256"):
            repo = self.root / algorithm
            self.git("init", "-q", f"--object-format={algorithm}", str(repo))
            empty[repo] = gitcall.git(repo, "write-tree")
            (repo / "z").touch()
            gitcall.git(repo, "add", "z")
            tree = gitcall.git(repo, "write-tree")
            blob = gitcall.git(repo, "rev-parse", f"{tree}:z")
            self.assertEqual(expensive(repo, tree, present), [("z", blob, 2)])
            self.assertEqual(expensive(repo, tree, repeats), [])
            if algorithm == "sha256":
                self.assertIsNone(expensive(repo, tree[:40], present))
                self.assertIsNone(expensive(repo, empty[repo][:40], present))
        for repo in empty:
            for source, tree in empty.items():
                self.assertEqual(expensive(repo, tree, present), [] if source == repo else None)

    def _observe(self, repo, tree, times, shared=None, pieces=3):
        shared = shared or {}
        total = sum(times.values()) + sum(cost for _, cost in shared.values())
        report = times, shared, total, pieces
        with patch.object(suite_maintenance.gitcall, "declared_at", return_value="check-all"), \
                patch.object(suite_maintenance.gitcall, "repository_ids",
                             return_value=("123456789abc", "0123456789ab")):
            return suite_maintenance.observation(repo, tree, {"check-all": report})["files"]

    def test_observation_retains_the_costliest_identical_pair_on_the_original_tree(self):
        for name, data in (("a/[t].js", "equal"), ("a/t.js", "equal"), (":foo?.sh", "equal"),
                           ("second", "other"), ("third", "other"), ("zz", "z"),
                           ("part::item", "z"), ("case#x", "z"), (" caf\xe9\u00a01 ", "z")):
            (self.repo / os.fsdecode(name.encode())).write_text(data)
        (self.repo / ":foo?.sh").chmod(0o755)
        self.git("add", "-A")
        tree = self.git("write-tree")
        a, b = ":foo?.sh", "a/[t].js"
        equal, Z = self.git("rev-parse", f"{tree}:{a}"), self.git("rev-parse", f"{tree}:z")
        slow, other = self.git("rev-parse", f"{tree}:B"), self.git("rev-parse", f"{tree}:third")
        (self.repo / "later").write_text("z")
        (self.repo / b).write_text("no longer equal")
        self.git("add", "-A")
        self.git("replace", tree, self.git("write-tree"))
        with patch.dict(os.environ, GIT_GLOB_PATHSPECS="1", GIT_NOGLOB_PATHSPECS="1",
                        GIT_ICASE_PATHSPECS="1", GIT_LITERAL_PATHSPECS="1"):
            price = {"B": 120, "a": 12, "link": 11, "z": 10, "later": 10, " caf\xe9\u00a01 ": 9.5,
                     "case#x": 9, "part::item": 9, "second": 7, a: 6, b: 5, "third": 4, "zz": 0}
            # Standalone expensive() stays limited to its original budget.
            self.assertEqual(expensive(self.repo, tree, (price, {}, sum(price.values()), 3)),
                             [("B", slow, 120)])
            self.assertEqual(self._observe(self.repo, tree, price),
                             [("B", slow, 120), (a, equal, 6), (b, equal, 5)])
            price["third"] = 6
            self.assertEqual(self._observe(self.repo, tree, price),
                             [("B", slow, 120), ("second", other, 7), ("third", other, 6)])
            price[b] = 6
            self.assertEqual(self._observe(self.repo, tree, price),
                             [("B", slow, 120), (a, equal, 6), (b, equal, 6)])
            # Straddling budget, shared-label exclusion, and bounded split inventory.
            self.assertEqual(self._observe(self.repo, tree, {"z": 75, "B": 14, "zz": 3, "second": 0},
                                           {"third": (2, 7)}), [("z", Z, 75), ("zz", Z, 3)])
            self.assertEqual(self._observe(self.repo, tree, {"z": 75, "B": 14, "second": 0},
                                           {"zz": (2, 7)}), [("z", Z, 75)])
            with patch.object(verification_patterns, "MAX_TESTS", 2):
                self.assertEqual(self._observe(self.repo, tree, {"z": 75, "B": 14, "zz": 3}),
                                 [("z", Z, 75)])
            dotgit = gitcall.git(self.repo, "mktree", data=f"100644 blob {slow}\tB\n100644 blob {Z}\t.GiT\n100644 blob {Z}\tz\n")
            self.assertEqual(self._observe(self.repo, dotgit, {"B": 100, ".GiT": 10, "z": 5}),
                             [("B", slow, 100)])

    def test_observation_splits_oversized_lookups_handles_formats_and_stops(self):
        (self.repo / "copy").write_text("z")
        other = self.repo / "a/other"
        other.mkdir()
        (other / "file").write_text("z")
        self.git("add", "-A")
        tree = self.git("write-tree")
        Z, B = self.git("rev-parse", f"{tree}:z"), self.git("rev-parse", f"{tree}:B")
        price = {"B": 500, "z": 4, "copy": 9, **{f"absent{n}": 1 for n in range(25)}}
        real, error = subprocess.run, errno.E2BIG

        def capped(args, **kw):
            if "--" in args and len(args) - args.index("--") > 10:
                raise OSError(error, "too many paths")
            return real(args, **kw)

        # Five names cost one piece. Missing e still counts, so z stays out.
        report = dict.fromkeys("zedcbB", 1), {"copy": (2, 4)}, 10, 2
        expected = [self.row(name, 1) for name in "Bbcd"]
        with patch.object(subprocess, "run", capped):
            self.assertEqual(expensive(self.repo, tree, report), expected)
            self.assertEqual(self._observe(self.repo, tree, price),
                             [("B", B, 500), ("copy", Z, 9), ("z", Z, 4)])
            error = errno.EIO
            self.assertIsNone(expensive(self.repo, tree, report))
            self.assertEqual(self._observe(self.repo, tree, price), [("B", B, 500)])

        for exc in (record.StopRequested, gitcall.Stopped):
            def stopping(args, _exc=exc, **kw):
                if "ls-tree" in args:
                    raise _exc("stop")
                return real(args, **kw)
            with self.subTest(exc=exc), patch.object(subprocess, "run", stopping), self.assertRaises(exc):
                self._observe(self.repo, tree, price)

        for failure in (subprocess.TimeoutExpired("git", 1), OSError(errno.E2BIG, "single name")):
            def failing(args, _failure=failure, **kw):
                if "ls-tree" in args:
                    raise _failure
                return real(args, **kw)
            with self.subTest(failure=failure), patch.object(subprocess, "run", failing):
                self.assertEqual(self._observe(self.repo, tree, price), [("B", B, 500)])

        # Missing subtree preserves slow shortlist when requested, and does not block unrelated pairs.
        oid = self.git("rev-parse", f"{tree}:a/other")
        (self.repo / ".git/objects" / oid[:2] / oid[2:]).unlink()
        self.assertEqual(self._observe(self.repo, tree, {"B": 500, "a": 10, "a/other": 9, "copy": 8, "z": 4}),
                         [("B", B, 500), ("copy", Z, 8), ("z", Z, 4)])
        self.assertEqual(self._observe(self.repo, tree, {"B": 500, "a/other/file": 10, "copy": 8, "z": 4}),
                         [("B", B, 500)])

        # Both SHA-1 and SHA-256 trees (and empty trees) work, plus a real oversized argv.
        for algorithm in ("sha1", "sha256"):
            repo = self.root / f"dup-{algorithm}"
            self.git("init", "-q", f"--object-format={algorithm}", str(repo))
            empty = gitcall.git(repo, "write-tree")
            self.assertEqual(self._observe(repo, empty, {"a": 2, "b": 1}), [])
            for name, text in (("big", "big"), ("x", "same"), ("y", "same")):
                (repo / name).write_text(text)
            gitcall.git(repo, "add", ".")
            t = gitcall.git(repo, "write-tree")
            big_oid, same_oid = (gitcall.git(repo, "rev-parse", f"{t}:{n}") for n in ("big", "x"))
            self.assertEqual(self._observe(repo, t.upper(), {"big": 100, "x": 3, "y": 2}),
                             [("big", big_oid, 100), ("x", same_oid, 3), ("y", same_oid, 2)])

        prefix = "d/" * 490
        huge = {"B": 50000, **{f"{prefix}absent{n:04d}": 2 for n in range(2500)}, "copy": 1.5, "z": 1.0}
        self.assertEqual(self._observe(self.repo, tree, huge),
                         [("B", B, 50000), ("copy", Z, 1.5), ("z", Z, 1.0)])

    def test_a_raw_report_of_two_trees_prices_the_files_a_change_touches(self):
        def report(before, after):
            return gitcall.git(self.repo, "diff-tree", "-r", "--raw", "-z", "--no-renames", before, after,
                               decode=bytes)

        (self.repo / "b").unlink()
        (self.repo / "d").rename(self.repo / "a/d")
        for name in ("c", " caf\xe9\u00a01 "):
            (self.repo / os.fsdecode(name.encode())).write_text("edited")
        (self.repo / ":foo?.sh").chmod(0o644)
        self.git("add", "-A")
        tree = self.git("write-tree")
        raw = report(self.tree, tree)
        prices = {"b": 2, "c": 1.5, "a/d": 0.25, " caf\xe9\u00a01 ": 0, "a": 4, "z": 9}
        self.assertEqual(verification_delta.parse(raw, self.tree, tree, prices),
                         {"base": self.tree, "tree": tree, "changed": 6, "removed": 1,
                          "names": [" caf\xe9\u00a01 ", "a/d", "c"], "seconds": 1.75})
        zero, blob = b"0" * len(tree), self.git("rev-parse", f"{tree}:c").encode()

        def add(oid, path):
            return raw + b":000000 100644 %b %b A\0%b\0" % (zero, oid, path)

        self.assertEqual(verification_delta.parse(add(blob, b"e"), self.tree, tree, prices)["changed"], 7)
        for out in (add(blob, b"c"), add(zero, b"e"), add(blob, b"a//e"), add(blob, b"a/.GiT/e"),
                    add(blob, b"e\0f"), add(blob + b"0" * 24, b"e"), raw.replace(b" M\0", b" X\0"), raw[:-1],
                    raw + b":100644 100644 %b %b M\0e\0" % (blob, blob)):
            with self.subTest(out=out):
                self.assertIsNone(verification_delta.parse(out, self.tree, tree, prices))
        self.assertIsNone(verification_delta.parse(raw, self.tree, tree, {**prices, "a//d": 1}))
        with patch.object(verification_delta, "LIMIT", len(raw) - 1):
            self.assertIsNone(verification_delta.parse(raw, self.tree, tree, prices))
        self.assertIsNone(verification_delta.parse(b"", self.tree, "b" * (104 - len(tree)), {}))
        (self.repo / "link").unlink()
        (self.repo / "link").symlink_to("c")
        self.git("add", "link")
        linked = self.git("write-tree")
        self.assertIsNone(verification_delta.parse(report(tree, linked), tree, linked, {}))

    def test_direct_reads_two_stored_trees_in_either_format_and_never_the_checkout(self):
        prices = {"t.js": 2.5, "old": 4, "gone/x.py": 1}
        for algorithm in ("sha1", "sha256"):
            repo = self.root / algorithm
            self.git("init", "-q", f"--object-format={algorithm}", str(repo))
            for name in ("t.js", "old", "keep.js", "was.js"):
                (repo / name).write_text(name)
            gitcall.git(repo, "add", ".")
            base = gitcall.git(repo, "write-tree")
            for name in ("t.js", "keep.js"):
                (repo / name).write_text("edited")
            for name in ("old", "was.js"):
                (repo / name).unlink()
            (repo / "sub").mkdir()
            (repo / "gone").mkdir()
            for name in ("new.js", "plain", "n.md", "sub/t.js", "T.JS", "gone/y.py"):
                (repo / name).write_text(name)
            gitcall.git(repo, "add", "-A")
            after = gitcall.git(repo, "write-tree")
            empty = gitcall.git(repo, "hash-object", "-w", "-t", "tree", "/dev/null")
            # Git refuses this configuration, so a report despite it read none.
            (repo / ".git/config").write_text("[broken")
            self.assertEqual(verification_delta.direct(repo, base, after, prices), {
                "base": base, "tree": after, "changed": 10, "removed": 1, "names": ["t.js"], "seconds": 2.5,
                "paths": ["T.JS", "gone/y.py", "keep.js", "n.md", "new.js", "old", "plain", "sub/t.js",
                          "t.js", "was.js"],
                "unpriced": ["gone/y.py", "new.js", "plain"]})
            for pair in ((empty, after), (base, empty)):
                with self.subTest(algorithm=algorithm, pair=pair):
                    self.assertIsNone(verification_delta.direct(repo, *pair, prices))

    def test_direct_takes_only_two_full_nonempty_trees_and_their_whole_report(self):
        (self.repo / "b").write_text("edited")
        self.git("add", "b")
        after, width = self.git("write-tree"), len(self.tree)
        commit = gitcall.git(self.repo, "commit-tree", after, "-m", "init", env=gitcall.STAMP)
        gitcall.git(self.repo, "tag", "-a", "sample", after, "-m", "tree", env=gitcall.STAMP)
        tag, blob = self.git("rev-parse", "sample"), self.git("rev-parse", f"{after}:b")
        empty = self.git("hash-object", "-t", "tree", "/dev/null")
        for base, tree in ((self.tree, None), ("HEAD", after), (self.tree.upper(), after),
                           (self.tree[:-1], after), (self.tree, "0" * width), (self.tree, "f" * width),
                           (self.tree, "a" * (104 - width)), (commit, after), (self.tree, tag),
                           (self.tree, blob), (empty, after), (after, empty)):
            with self.subTest(base=base, tree=tree):
                self.assertIsNone(verification_delta.direct(self.repo, base, tree, {}))
        for checkout in (self.root, os.fsencode(self.repo)):
            self.assertIsNone(verification_delta.direct(checkout, self.tree, after, {}))
        self.assertIsNone(verification_delta.direct(self.repo, self.tree, after, {"a//b": 1}))
        raw = gitcall.git(self.repo, "diff-tree", "-r", "--raw", "-z", "--no-renames", self.tree, after,
                          decode=bytes)
        with patch.object(verification_delta, "LIMIT", len(raw)):
            self.assertEqual(verification_delta.direct(self.repo, self.tree, after, {})["paths"], ["b"])
        with patch.object(verification_delta, "LIMIT", len(raw) - 1):
            self.assertIsNone(verification_delta.direct(self.repo, self.tree, after, {}))

    def test_direct_stops_git_at_a_diagnostic_or_any_bound_and_reaps_it_on_every_exit(self):
        (self.repo / "b").write_text("edited")
        self.git("add", "b")
        after, git, fake = self.git("write-tree"), shutil.which("git"), self.root / "bin/git"
        fake.parent.mkdir()

        def direct(action, command="diff-tree"):
            fake.write_text(f'#!/bin/sh\n[ "$1" = {command} ] && {action}\nexec "{git}" "$@"\n')
            fake.chmod(0o755)
            return verification_delta.direct(self.repo, self.tree, after, {})

        with patch.dict(os.environ, PATH=f"{fake.parent}{os.pathsep}{os.environ['PATH']}"):
            self.assertEqual(direct(":")["paths"], ["b"])
            # Reading stops at the first diagnostic or past LIMIT, however long Git would go on.
            for action, command in (("echo warning >&2", "diff-tree"), ("exec yes warning >&2", "cat-file"),
                                    ("exec yes", "diff-tree"),
                                    (f'{{ "{git}" "$@"; exit 3; }}', "diff-tree")):
                with self.subTest(action=action, command=command):
                    self.assertIsNone(direct(action, command))
            with patch.object(gitcall, "local_cap", return_value=0):
                self.assertIsNone(direct("exec sleep 60", "cat-file"))

            def stalled(**poll):  # cat-file answers, then diff-tree hangs while poll does as told
                with patch.object(verification_delta, "select", Mock(POLLIN=select.POLLIN)) as stub:
                    stub.poll.side_effect = [select.poll(), Mock(poll=Mock(**poll))]
                    return direct("exec sleep 60")

            self.assertIsNone(stalled(return_value=[]))  # the deadline passed with Git silent
            with self.assertRaises(gitcall.Stopped):
                stalled(side_effect=gitcall.Stopped)
            stops, kill = [], subprocess.Popen.kill

            def stopped_first(proc):  # Ctrl-C, after which Popen waits only briefly, lands on cleanup
                if proc.poll() is None and not stops:
                    stops.append(proc)
                    raise KeyboardInterrupt
                kill(proc)

            with patch.object(subprocess.Popen, "kill", stopped_first), self.assertRaises(KeyboardInterrupt):
                stalled(return_value=[])
            self.assertTrue(stops)
        self.assertRaises(ChildProcessError, os.waitpid, -1, os.WNOHANG)

        now, wait = [0], subprocess.Popen.wait

        def resumed_late(proc, *args, **kwargs):  # Git ends in time, the parent resumes after it
            code = wait(proc, *args, **kwargs)
            now[0] = 2
            return code

        with patch.object(verification_delta.time, "monotonic", lambda: now[0]), \
                patch.object(subprocess.Popen, "wait", resumed_late), \
                patch.object(gitcall, "local_cap", return_value=1):
            self.assertIsNone(verification_delta.direct(self.repo, self.tree, after, {}))


if __name__ == "__main__":
    unittest.main()
