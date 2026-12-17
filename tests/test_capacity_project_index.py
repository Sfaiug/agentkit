"""A project view leaves another run's index as it found it and names only real edits.

Each checkout records its files at a past time and a touch moves a file to a later past time, so
Git sees the stat change and no entry is racily clean.
"""

import errno
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import orch
from fixtures.akbin import Home, LOG
from fixtures.gitrig import Rig

PAST = 1_600_000_000
BLOB = b"\x00\x01\x02"
FILES = {"touched.txt": b"text\n", "touched.bin": BLOB, "empty.txt": b"", "blank.txt": b"\n",
         "edited.txt": b"one\n", "edited.bin": BLOB, "mode.sh": b"echo\n", "staged.txt": b"one\n",
         ".gitattributes": b"*.dat filter=strip\n", "data.dat": b"SMUDGED:x\n",
         "tab\tname.txt": b"t\n", ":edited": b"t\n", "new\nline.txt": b"t\n", 'quo"te.txt': b"t\n",
         os.fsdecode(b"\xff.bin"): BLOB}
# data.dat holds its blob once the index's attributes clean it, though none are left on disk
TOUCHED = ["touched.txt", "touched.bin", "empty.txt", "data.dat", "tab\tname.txt"]
EDITED = {"edited.txt": b"two\n", "edited.bin": b"\x00\x01\x03", "blank.txt": b"\n\n",
          ":edited": b"u\n", "new\nline.txt": b"u\n", 'quo"te.txt': b"u\n",
          os.fsdecode(b"\xff.bin"): b"\x00\x01\x03", "staged.txt": b"two\n"}
CHANGED = sorted([*EDITED, "mode.sh", ".gitattributes"])


def git(tree, *args):
    return os.fsdecode(subprocess.run(["git", "-C", str(tree), *args], check=True,
                                      capture_output=True).stdout).strip()


def touch(tree, *names, at=PAST + 60):
    for name in names:
        os.utime(tree / name, (at, at))


def settle(tree):
    """Record every tracked file at a past time, as a run's long-written index has them."""
    touch(tree, *filter(None, git(tree, "ls-files", "-z").split("\0")), at=PAST)
    git(tree, "update-index", "-q", "--refresh")


def index(tree):
    """The index files' identity and bytes, and their times but for a shared index's, which
    Git freshens as it reads it."""
    gitdir = Path(git(tree, "rev-parse", "--absolute-git-dir"))
    return {path.name: (path.stat().st_ino, path.read_bytes(),
                        path.name.startswith("sharedindex.") or path.stat().st_mtime_ns)
            for path in gitdir.iterdir() if path.name.startswith(("index", "sharedindex."))}


class ProjectIndex(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        self.enterContext(patch.dict(os.environ, self.home.env, clear=True))

    def changed(self, tree, base, run=subprocess.run):
        with patch.object(orch.subprocess, "run", run):
            return sorted(orch.changed_files({"worktree": str(tree), "base_sha": base},
                                             self.home.path))

    def blobless(self, source):
        """A clone of source without its blobs, logging each fetch of one, its files settled."""
        source.origin("config", "uploadpack.allowFilter", "true")
        repo = self.home.path / "code/acme"
        source.git("clone", "-q", "--filter=blob:none", source.bare.as_uri(), str(repo))
        upload = self.home.refuse("upload-pack", LOG + 'exec git-upload-pack "$@"\n')
        git(repo, "config", "remote.origin.uploadpack", shlex.quote(str(upload)))
        settle(repo)
        return repo

    def test_touches_leave_every_layout_index_and_only_edits_are_named(self):
        rig = Rig(self.home, "acme")
        rig.git("config", "filter.strip.clean", "sed s/^SMUDGED://")
        rig.git("config", "filter.strip.smudge", "sed s/^/SMUDGED:/")
        for name, data in FILES.items():
            (rig.path / name).write_bytes(data)
        rig.git("add", "-A")
        rig.git("commit", "-qm", "files")
        base = rig.git("rev-parse", "HEAD")
        trees = {"ordinary": rig.path}
        for name in ("linked", "split"):
            trees[name] = self.home.path / ".agentkit/wt" / name
            rig.git("worktree", "add", "-q", "--detach", str(trees[name]), base)
        git(trees["split"], "update-index", "--split-index")
        for layout, tree in trees.items():
            with self.subTest(layout):
                settle(tree)
                touch(tree, *TOUCHED)
                for name, data in EDITED.items():
                    (tree / name).write_bytes(data)
                    touch(tree, name)
                git(tree, "add", "staged.txt")
                touch(tree, "staged.txt", at=PAST + 120)
                (tree / "mode.sh").chmod(0o755)
                (tree / ".gitattributes").unlink()
                before = index(tree)
                self.assertEqual(layout == "split", any(
                    name.startswith("sharedindex.") for name in before))
                self.assertEqual(self.changed(tree, base), CHANGED)
                self.assertEqual(index(tree), before)

        tree = trees["ordinary"]
        for setting in ("1", "00"):
            with self.subTest("the caller's literal pathspecs", setting=setting), \
                    patch.dict(os.environ, GIT_LITERAL_PATHSPECS=setting):
                self.assertEqual(self.changed(tree, base), CHANGED)

        with self.subTest("a small argument limit"):
            batches, real = [], subprocess.run

            def limited(argv, **kw):
                if "-G^" in argv:
                    batches.append(paths := argv[argv.index("--") + 1:])
                    if len(paths) > 3:
                        raise OSError(errno.E2BIG, os.strerror(errno.E2BIG))
                return real(argv, **kw)

            self.assertEqual(self.changed(tree, base, limited), CHANGED)
            self.assertGreater(len(batches[0]), 3)
            self.assertEqual(sorted(spec.split(")", 1)[1] for batch in batches if len(batch) <= 3
                                    for spec in batch), sorted([*TOUCHED, *EDITED]))

    def test_missing_old_content_keeps_the_raw_word_and_is_never_fetched(self):
        source = Rig(self.home, "source", files={"a.txt": "text\n", "b.bin": "\0\1\2",
                                                 "gone.txt": "v0\n"})
        base = source.head()
        gone = source.git("rev-parse", f"{base}:gone.txt")
        source.commit({"gone.txt": "v1\n"})
        repo = self.blobless(source)
        touch(repo, "a.txt", "b.bin", "gone.txt")
        real = shutil.which("git", path=os.environ["PATH"])
        for label in ("git", "git too old for GIT_NO_LAZY_FETCH"):
            for icase in ("", "1"):
                with self.subTest(label, icase=icase), \
                        patch.dict(os.environ, GIT_ICASE_PATHSPECS=icase):
                    before = index(repo)
                    self.assertEqual(self.changed(repo, base), ["gone.txt"])
                    self.assertEqual(index(repo), before)
                    self.assertEqual(self.home.calls("upload-pack"), [])
                    self.assertIn("?" + gone, git(repo, "rev-list", "--objects",
                                                  "--missing=print", "--no-walk", base).split())
            self.home.fake("git", f'#!/bin/sh\nunset GIT_NO_LAZY_FETCH\nexec {shlex.quote(real)} '
                                  '"$@"\n')

    def test_case_insensitive_pathspecs_never_select_a_path_left_unchecked(self):
        (self.home.path / "fold").touch()
        if (self.home.path / "FOLD").exists():
            self.skipTest("this filesystem cannot hold two paths differing only in case")
        source = Rig(self.home, "source", files={"A.txt": "kept\n", "a.txt": "old\n",
                                                 "Lib": "kept\n", "lib/x": "old\n"})
        base = source.head()
        old = "?" + source.git("rev-parse", f"{base}:a.txt")
        source.commit({"a.txt": "new\n", "lib/x": "new\n"})
        repo = self.blobless(source)
        touch(repo, "A.txt", "Lib")
        for icase in ("", "1"):
            with self.subTest(icase=icase), patch.dict(os.environ, GIT_ICASE_PATHSPECS=icase):
                self.assertEqual(self.changed(repo, base), ["a.txt", "lib/x"])
                self.assertEqual(self.home.calls("upload-pack"), [])
                self.assertIn(old, git(repo, "rev-list", "--objects", "--missing=print",
                                       "--no-walk", base).split())


if __name__ == "__main__":
    unittest.main()
