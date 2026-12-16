"""Costly-file evidence can borrow objects, never fetch them."""

import json
import os
import shlex
import shutil
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import gitcall
from agentkit.suite_maintenance import expensive


def git(repo, *args, env=None):
    # A caller's URL rewrites must never take a fixture clone off this machine.
    clean = dict.fromkeys(k for k in os.environ if k.startswith("GIT_") and k != "GIT_DEFAULT_HASH")
    clean.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
    return gitcall.git(repo, *args, env=clean | (env or {}))


class LocalObjects(Sandbox):
    def setUp(self):
        super().setUp()
        self.source = self.root / "source"
        git(self.root, "init", "-q", str(self.source))
        (self.source / "dir").mkdir()
        (self.source / "dir/test").touch()
        (self.source / "[case]").write_bytes(b"case")
        git(self.source, "add", ".")
        git(self.source, "commit", "-qm", "base", env=gitcall.STAMP)
        self.tree = git(self.source, "rev-parse", "HEAD^{tree}")
        self.row = ("[case]", git(self.source, "rev-parse", "HEAD:[case]"), 2)
        self.report = {"[case]": 2}, {}, 2, 1

    def test_linked_checkout_borrows_through_the_common_stores_alternate(self):
        shared = self.root / "shared:store"
        linked = self.root / os.fsdecode("linked\u00a0".encode())
        git(self.root, "clone", "-q", "--shared", str(self.source), str(shared))
        git(shared, "worktree", "add", "-q", "--detach", str(linked))
        alias = self.root / "alias"
        alias.symlink_to(linked)
        self.assertEqual(expensive(alias, self.tree, self.report), [self.row])
        head, = (shared / ".git/worktrees").glob("*/HEAD")
        head.unlink()
        self.assertIsNone(expensive(alias, self.tree, self.report))

    def test_trailing_space_in_a_git_pointer_names_a_different_store(self):
        other = self.root / "other"
        store = self.source / ".git "
        git(self.root, "init", "-q", "--separate-git-dir", str(store), str(other))
        (other / "[case]").touch()
        git(other, "add", ".")
        tree = git(other, "write-tree")
        row = ("[case]", git(other, "rev-parse", f"{tree}:[case]"), 2)
        self.assertIsNone(expensive(other, self.tree, self.report))
        self.assertEqual(expensive(other, tree, self.report), [row])
        (self.source / ".git/commondir").write_bytes(os.fsencode(store) + b"\n")
        self.assertEqual(expensive(self.source, tree, self.report), [row])

    def test_git_pointers_traverse_each_directory_before_dot_dot(self):
        other = self.root / "other"
        git(self.root, "init", "-q", str(other))
        (other / "link").symlink_to(self.source / "dir")
        for checkout, name, prefix in ((self.root, ".git", b"gitdir: "), (other, ".git/commondir", b"")):
            for path, expected in ((other / "link/../.git", [self.row]),
                                   (self.source / "missing/../.git", None),
                                   (self.source / "[case]/../.git", None)):
                with self.subTest(pointer=name, path=path):
                    (checkout / name).write_bytes(prefix + os.fsencode(path) + b"\n")
                    self.assertEqual(expensive(checkout, self.tree, self.report), expected)

    def test_checkout_needs_its_head_even_when_the_objects_remain(self):
        git(self.source, "read-tree", "--empty")
        empty = git(self.source, "write-tree")

        def evidence():
            return [expensive(self.source, tree, self.report) for tree in (self.tree, empty)]

        head = self.source / ".git/HEAD"
        head.unlink()
        self.assertEqual(evidence(), [None, None])
        head.symlink_to("refs/heads/unborn")
        self.assertEqual(evidence(), [[self.row], []])
        head.unlink()
        head.touch()
        self.assertEqual(evidence(), [None, None])

    def test_inherited_repository_and_config_cannot_supply_or_hide_evidence(self):
        empty = self.root / "empty"
        git(self.root, "init", "-q", str(empty))
        for checkout, other, expected in ((empty, self.source, None), (self.source, empty, [self.row])):
            directory = str(other / ".git")
            objects = str(other / ".git/objects")
            for override in (dict(GIT_DIR=directory, GIT_COMMON_DIR=directory, GIT_WORK_TREE=str(other)),
                             dict(GIT_OBJECT_DIRECTORY=objects),
                             dict(GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)):
                with self.subTest(override=override), patch.dict(os.environ, override):
                    self.assertEqual(expensive(checkout, self.tree, self.report), expected)

        bad = self.root / ".gitconfig"
        bad.write_text('[url "https://example.invalid/"]\n insteadOf = file:///\n')
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(bad), GIT_ALLOW_PROTOCOL="file"):
            partial = self.partial(1)
        bad.write_text("[invalid\n")
        with patch.dict(os.environ, GIT_CONFIG_SYSTEM=str(bad), GIT_CONFIG_GLOBAL=str(bad),
                        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.abbrev", GIT_CONFIG_VALUE_0="bad",
                        GIT_CONFIG_PARAMETERS="invalid", GIT_LITERAL_PATHSPECS="1"):
            self.assertEqual(expensive(self.source, self.tree, self.report), [self.row])
            report = {"dir": 3, "[case]": 2}, {}, 5, 1
            self.assertEqual(expensive(partial, self.tree, report), [self.row])

    def test_missing_or_ambiguous_store_cannot_borrow_from_another_checkout(self):
        # Splitting this checkout's store at the newline would expose the source's objects.
        ambiguous = self.source / ".git/objects\nextra"
        git(self.root, "init", "-q", str(ambiguous))
        for checkout in (None, "", self.source / "dir", self.source / "missing", ambiguous):
            self.assertIsNone(expensive(checkout, self.tree, self.report))
        (self.source / ".git/objects").rename(self.root / "gone")
        self.assertIsNone(expensive(self.source, self.tree, self.report))
        (self.source / ".git/objects").symlink_to(self.root / "gone")
        self.assertEqual(expensive(self.source, self.tree, self.report), [self.row])

    def partial(self, depth):
        repo = self.root / f"partial-{depth}"
        git(self.source, "config", "uploadpack.allowFilter", "true")
        git(self.root, "clone", "-q", "--no-checkout", f"--filter=tree:{depth}",
            self.source.as_uri(), str(repo))
        return repo

    def test_missing_objects_never_launch_fetch_even_on_old_git(self):
        trace = self.root / "trace"
        shim = self.root / "git"
        shim.write_text("#!/bin/sh\nunset GIT_NO_LAZY_FETCH\n"
                        f"export GIT_TRACE2_EVENT={shlex.quote(str(trace))}\n"
                        f'exec {shlex.quote(shutil.which("git"))} "$@"\n')
        shim.chmod(0o755)
        empty, root_only = self.partial(0), self.partial(1)
        for repo, name, expected in ((empty, "dir", None), (root_only, "dir", [self.row]),
                                     (root_only, "dir/test", None)):
            with self.subTest(repo=repo.name, name=name):
                objects = repo / ".git/objects"

                def snapshot():
                    return {p: p.read_bytes() for p in objects.rglob("*") if p.is_file()}

                before = snapshot()
                trace.write_text("")
                with patch.dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}"):
                    result = expensive(repo, self.tree, ({name: 3, "[case]": 2}, {}, 5, 1))
                events = list(map(json.loads, trace.read_text().splitlines()))
                commands = [e["name"] for e in events if e["event"] == "cmd_name"]
                self.assertIn("diff-tree", commands)
                children = [e["argv"] for e in events if e["event"] == "child_start"]
                self.assertFalse(any("fetch" in args for args in children), children)
                self.assertEqual(snapshot(), before)
                self.assertEqual(result, expected)
                if name == "dir/test":
                    self.assertIn("ls-tree", commands)


if __name__ == "__main__":
    unittest.main()
