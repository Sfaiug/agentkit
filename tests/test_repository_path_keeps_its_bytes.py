"""A repository is found where its path's bytes say, whatever they are: a linked worktree names
its main checkout and the same repository, a run's checkout is made, marked and cleared when
abandoned, in-progress state is seen and the repository locks, each through git directory paths
read byte for byte and named as the filesystem names them -- under an ASCII filesystem encoding
too."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, gitcall, land, record, retention, verification_checkout

# a carriage return, which text folds into a newline; a byte that is not UTF-8; and UTF-8, which
# an ASCII filesystem encoding spells otherwise
NAMES = (b"acme\rwidgets", b"acme\xffwidgets", "acme-é-widgets".encode())


class RepositoryPathBytes(unittest.TestCase):
    def setUp(self):
        # resolved, as git names a directory: TMPDIR may reach it through a link
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(config, "HOME", self.root / ".agentkit"))

    def repository(self, name):
        """(main checkout, linked worktree) of a new repository named `name`."""
        repo, linked = self.root / os.fsdecode(name), self.root / os.fsdecode(name + b"-linked")
        repo.mkdir()
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        for args in (("init", "-q"),
                     ("-c", "user.name=Acme", "-c", "user.email=acme@example.test", "commit", "-q",
                      "--allow-empty", "-m", "initial"),
                     ("worktree", "add", "-q", "--detach", str(linked), "HEAD")):
            subprocess.run(["git", "-C", str(repo), *args], env=env, check=True,
                           capture_output=True)
        return repo, linked

    def test_a_linked_worktree_names_its_main_checkout_and_its_repository(self):
        for name in NAMES:
            with self.subTest(name=name):
                repo, linked = self.repository(name)
                self.assertEqual(gitcall.main_checkout(linked), repo)
                self.assertEqual(gitcall.repository_id(linked), gitcall.repository_id(repo))

    def test_reviewer_gets_a_private_checkout(self):
        out = self.root / "round" / "reviewer"
        for name in (*NAMES, b"acme\n"):
            repo, linked = self.repository(name)
            (repo / ".git/info/exclude").write_bytes(b"ignored\n")
            for wt in (repo, linked):
                with self.subTest(wt=wt):
                    (wt / "item").write_bytes(b"staged\n")
                    gitcall.git(wt, "add", "item")
                    with gitcall.reviewer_checkout(wt, out, self.fail) as review:
                        self.assertEqual(review, out.parent / "review-checkout")
                        self.assertEqual(gitcall.git(review, "show", ":item"), "staged")
                        self.assertEqual((review / ".git/info/exclude").read_bytes(), b"ignored\n")

    def test_review_borrows_objects_through_the_source_checkout(self):
        out = self.root / "round" / "reviewer"
        for number, alternate in enumerate((None, b"../store\n", b'"../store"\n')):
            with self.subTest(alternate=alternate):
                repo, _ = self.repository(b'acme%d"\\\xff\n' % number)
                objects = repo / ".git/objects"
                store = objects.rename(repo / ".git/store")
                if alternate is None:
                    objects.symlink_to(store)
                else:
                    (objects / "info").mkdir(parents=True)
                    (objects / "info/alternates").write_bytes(alternate)
                with gitcall.reviewer_checkout(repo, out, self.fail) as review:
                    self.assertNotEqual(review, repo)
                    self.assertEqual(gitcall.git(review, "show", "-s", "--format=%s"), "initial")

    def test_review_with_a_link_to_a_git_directory_outside_the_checkout(self):
        repo, _ = self.repository(b"acme\n")
        git_dir = (repo / ".git").rename(self.root / "store")
        (repo / ".git").symlink_to(git_dir)
        with gitcall.reviewer_checkout(repo, self.root / "reviewer", self.fail) as review:
            self.assertNotEqual(review, repo)
            self.assertEqual(gitcall.git(review, "show", "-s", "--format=%s"), "initial")

    def test_review_keeps_the_index_at_gits_alternate_depth_limit(self):
        pool, _ = self.repository(b"pool-\xff")
        repo = pool
        for level in range(6):
            target = self.root / (f"acme-{level}" if level < 5 else "acme\n")
            gitcall.git(repo, "clone", "-q", "--shared", str(repo), str(target))
            repo = target

        for borrowed in ("tree", "blob"):
            with self.subTest(borrowed=borrowed):
                (pool / "item").write_text(borrowed)
                gitcall.git(pool, "add", "item")
                if borrowed == "tree":
                    gitcall.git(pool, "write-tree")
                (repo / "item").write_text(borrowed)
                gitcall.git(repo, "add", "item")
                (repo / "item").write_text("unstaged")
                with gitcall.reviewer_checkout(repo, self.root / "reviewer", self.fail) as review:
                    self.assertNotEqual(review, repo)
                    self.assertEqual(gitcall.git(review, "show", ":item"), borrowed)
                    self.assertEqual((review / "item").read_text(), "unstaged")

    def test_a_run_s_checkout_is_made(self):
        for number, name in enumerate(NAMES):
            with self.subTest(name=name):
                repo, _ = self.repository(name)
                wt, _ = gitcall.make_worktree(repo, f"20261209-100{number}-fix-api", "fix-api", "HEAD")
                self.assertTrue(wt.is_dir())

    def test_the_repository_locks_its_own_git_directory(self):
        for name in NAMES:
            with self.subTest(name=name):
                repo, _ = self.repository(name)
                with gitcall.repository_lock(repo) as (_, common):
                    self.assertEqual(common, repo / ".git")

    def test_a_marked_worktree_is_marked_unlocked_and_cleared_when_abandoned(self):
        config.WT.mkdir(parents=True, exist_ok=True)
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        for number, name in enumerate(NAMES):
            with self.subTest(name=name):
                repo, _ = self.repository(name)
                marked = self.root / f"marked-{number}"
                code, out = gitcall.add_worktree(repo, marked, "--detach", "HEAD",
                                                 mark=land.SCRATCH_MARK)
                self.assertEqual(code, 0, out)
                private = repo / ".git" / "worktrees" / marked.name
                self.assertTrue((private / land.SCRATCH_MARK).is_file())
                self.assertFalse((private / "locked").exists())
                self.assertFalse(gitcall.in_progress(marked, "merge"))
                (private / "MERGE_HEAD").touch()
                self.assertTrue(gitcall.in_progress(marked, "merge"))

                scratch = config.WT / f"land-{number}"
                subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach",
                                str(scratch), "HEAD"], env=env, check=True, capture_output=True)
                (repo / ".git" / "worktrees" / scratch.name / land.SCRATCH_MARK).write_text(
                    '{"pid": null}')
                land._clear_left()
                self.assertFalse(scratch.exists())

    def test_inherited_git_dir_does_not_misdirect_scratch_marking_or_cleanup(self):
        config.WT.mkdir(parents=True, exist_ok=True)
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        repo, _ = self.repository(b"acme\rwidgets")
        live = config.WT / "land-live"
        dead = self.root / "land-dead"
        for path in (live, dead):
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach",
                            str(path), "HEAD"], env=env, check=True, capture_output=True)
        admin = repo / ".git" / "worktrees"
        (admin / live.name / land.SCRATCH_MARK).write_text(json.dumps(record.process_owner()))
        (admin / dead.name / land.SCRATCH_MARK).write_text('{"pid": null}')
        output = live / "check-output"
        output.write_text("current check\n")

        with patch.dict(os.environ, {"GIT_DIR": str(admin / dead.name)}):
            land._clear_left()
            self.assertTrue(output.is_file())
            marked = self.root / "marked-under-git-dir"
            code, out = gitcall.add_worktree(repo, marked, "--detach", "HEAD",
                                             mark=land.SCRATCH_MARK)
            self.assertEqual(code, 0, out)
            self.assertTrue((admin / marked.name / land.SCRATCH_MARK).is_file())
            self.assertFalse((admin / marked.name / "locked").exists())
            self.assertEqual((admin / dead.name / land.SCRATCH_MARK).read_text(), '{"pid": null}')

        other = self.root / "other"
        subprocess.run(["git", "-C", str(self.root), "clone", "-q", "--local", str(repo),
                        str(other)], env=env, check=True, capture_output=True)
        shared = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], env=env, check=True,
                                capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Acme",
                        "-c", "user.email=acme@example.test", "commit", "-qm", "local",
                        "--allow-empty"], env=env, check=True, capture_output=True)
        local = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], env=env, check=True,
                               capture_output=True, text=True).stdout.strip()
        with patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):
            for commit in (shared, local):
                with ExitStack() as opened:
                    scratch, why = land._scratch(repo, commit, opened)
                    self.assertIsNotNone(scratch, why)
                    correct = repo / ".git" / "worktrees" / scratch.name
                    wrong = other / ".git" / "worktrees" / scratch.name
                    self.assertTrue((correct / land.SCRATCH_MARK).is_file())
                    self.assertFalse((correct / "locked").exists())
                    self.assertFalse(wrong.exists())
                self.assertFalse(scratch.exists())
                self.assertFalse(correct.exists())
                self.assertFalse(wrong.exists())

    def test_add_worktree_keeps_caller_git_settings(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        repo, _ = self.repository(b"acme")
        hooks = self.root / "hooks"
        hooks.mkdir()
        hook = repo / ".git" / "hooks" / "post-checkout"
        hook.write_text("#!/bin/sh\nexit 42\n")
        hook.chmod(0o755)
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath",
                                     "GIT_CONFIG_VALUE_0": str(hooks)}):
            scratch = self.root / "hooks-scratch"
            code, out = gitcall.add_worktree(repo, scratch, "--detach", "HEAD",
                                             mark=land.SCRATCH_MARK)
            self.assertEqual(code, 0, out)
            private = repo / ".git" / "worktrees" / scratch.name
            self.assertTrue((private / land.SCRATCH_MARK).is_file())
            self.assertFalse((private / "locked").exists())
        hook.unlink()

        item = repo / "item"
        item.write_text("requested\n")
        subprocess.run(["git", "-C", str(repo), "add", "item"], env=env, check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Acme",
                        "-c", "user.email=acme@example.test", "commit", "-qm", "requested"],
                       env=env, check=True)
        requested = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], env=env,
                                   check=True, capture_output=True, text=True).stdout.strip()
        item.write_text("replacement\n")
        subprocess.run(["git", "-C", str(repo), "add", "item"], env=env, check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Acme",
                        "-c", "user.email=acme@example.test", "commit", "-qm", "replacement"],
                       env=env, check=True)
        subprocess.run(["git", "-C", str(repo), "replace", requested, "HEAD"], env=env, check=True)
        with patch.dict(os.environ, {"GIT_NO_REPLACE_OBJECTS": "1"}):
            scratch = self.root / "replace-scratch"
            code, out = gitcall.add_worktree(repo, scratch, "--detach", requested,
                                             mark=land.SCRATCH_MARK)
            self.assertEqual(code, 0, out)
            self.assertEqual((scratch / "item").read_text(), "requested\n")

        pool = self.root / "objects"
        subprocess.run(["git", "-C", str(self.root), "clone", "-q", "--local", str(repo),
                        str(pool)], env=env, check=True, capture_output=True)
        (pool / "item").write_text("from-pool\n")
        subprocess.run(["git", "-C", str(pool), "add", "item"], env=env, check=True)
        subprocess.run(["git", "-C", str(pool), "-c", "user.name=Acme",
                        "-c", "user.email=acme@example.test", "commit", "-qm", "from-pool"],
                       env=env, check=True)
        reviewed = subprocess.run(["git", "-C", str(pool), "rev-parse", "HEAD"], env=env,
                                  check=True, capture_output=True, text=True).stdout.strip()
        for key in ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_OBJECT_DIRECTORY"):
            with patch.dict(os.environ, {key: str(pool / ".git" / "objects")}):
                with ExitStack() as opened:
                    scratch, why = land._scratch(repo, reviewed, opened)
                    self.assertIsNotNone(scratch, why)
                    self.assertEqual((scratch / "item").read_text(), "from-pool\n")
                    self.assertTrue((repo / ".git" / "worktrees" / scratch.name).is_dir())

    def test_checkout_layout_snapshots_replacements_and_refusals(self):
        layout = gitcall.checkout_layout
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        git = lambda *a: subprocess.run(["git", *map(str, a)], cwd=self.root, env=env, check=True, capture_output=True)
        admin, repo, link, alias, sym, store, bare, hollow = (
            self.root / n for n in ("one\nadmin", "one\nrepo", "two\nlinks", "alias", "sym", "store", "bare.git", "hollow"))
        for args in (("--separate-git-dir", admin, repo), (sym,), ("--bare", bare)):
            git("init", "-q", *args)
        alias.symlink_to(repo)
        (sym / ".git").rename(store)
        (sym / ".git").symlink_to("../store")
        (hollow / ".git").mkdir(parents=True)
        (broken := admin / "worktrees/broken").mkdir(0, parents=True)
        self.addCleanup(broken.chmod, 0o700)
        cases = [(repo, repo, admin, admin), (alias, repo, admin, admin), (sym, sym, store, store)]
        for name in (*NAMES, b"acme\nwidgets"):
            main, linked = self.repository(name)
            l_own = Path(os.fsdecode((linked / ".git").read_bytes()[8:].rstrip(b"\r\n")))
            (linked / ".git").write_bytes(b"gitdir: " + os.fsencode(os.path.relpath(l_own, linked)) + b"\n")
            cases.extend(((main, main, main / ".git", main / ".git"), (linked, linked, l_own, main / ".git")))
        (main / "sub").mkdir()
        with patch.dict(os.environ, GIT_DIR=str(self.root / "wrong"), GIT_WORK_TREE=str(self.root / "other"), GIT_COMMON_DIR=str(bare)), \
                patch.object(subprocess, "Popen", side_effect=AssertionError), \
                patch.object(subprocess, "run", side_effect=AssertionError), \
                patch.object(config, "child_env", side_effect=AssertionError):
            for path, *want in cases:
                self.assertEqual((snap[:3] if (snap := layout(str(path))) else None, snap), (tuple(want), layout(path)), path)
            for bad in (self.root, bare, hollow, main / "sub", self.root / "missing",
                        f"{repo}\0", ".", "", Path("rel"), None, os.fsencode(repo)):
                self.assertIsNone(layout(bad), bad)
        broken.chmod(0o700)
        git("-C", repo, "-c", "user.name=A", "-c", "user.email=a@example.invalid", "commit", "-qm", "first", "--allow-empty")
        git("-C", repo, "worktree", "add", "--detach", "-q", link)
        own = Path(os.fsdecode((link / ".git").read_bytes()[8:].rstrip(b"\r\n")))
        def replace_dir(path):
            shutil.copytree(path, saved := self.root / "saved")
            shutil.rmtree(path)
            shutil.copytree(saved, path)
            shutil.rmtree(saved)
        os.mkfifo(fifo := self.root / "fifo")
        for target, path, change in (
                *((repo, p, replace_dir) for p in (repo, admin, admin / "objects", admin / "refs")),
                (link, own, replace_dir), (link, admin, replace_dir),
                *((main, p, replace_dir) for p in (main, main / ".git", main / ".git/objects", main / ".git/refs")),
                (link, link / ".git", lambda p: p.write_bytes(b"gitdir: " + os.fsencode(os.path.relpath(own, link)) + b"\n")),
                (link, own / "commondir", lambda p: p.write_bytes(os.fsencode(admin) + b"\n")),
                (main, main / ".git/HEAD", lambda p: (raw := p.read_bytes(), p.unlink(), p.write_bytes(raw))),
                (repo, admin / "HEAD", lambda p: (p.unlink(), p.symlink_to("refs/heads/unborn")))):
            before, since, tick = layout(target), os.stat(path).st_ctime_ns, self.root / "tick"
            while (tick.touch() or os.stat(tick).st_ctime_ns) <= since:
                time.sleep(0.001)
            change(path)
            self.assertTrue((after := layout(target)) and after != before, (target, path))
        for path, spoil in (
                *((p, fn) for p in (repo / ".git", admin / "HEAD", admin / "commondir")
                  for fn in (os.mkfifo, lambda q: q.symlink_to(fifo))),
                (admin / "commondir", lambda p: p.symlink_to(self.root / "missing")), (admin / "commondir", Path.mkdir),
                (admin / "HEAD", lambda p: None), (admin / "objects", lambda p: p.write_bytes(b"x")),
                (admin / "refs", lambda p: None), (admin / "HEAD", lambda p: p.write_bytes(b"x" * (gitcall.METADATA_CAP + 1)))):
            kept, had = self.root / "kept", os.path.lexists(path)
            had and path.rename(kept)
            spoil(path)
            self.assertIsNone(layout(repo), path)
            path.rmdir() if path.is_dir() and not path.is_symlink() else path.unlink(missing_ok=True)
            had and kept.rename(path)
            self.assertIsNotNone(layout(repo), path)
        for exc in (record.StopRequested("stopped"), gitcall.Stopped("stopped")):
            with patch.object(os, "lstat", side_effect=exc):
                self.assertRaises(type(exc), layout, repo)

    def test_verification_checkout_refuses_replaced_and_conflicting_sources(self):
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        git = lambda *a, **k: subprocess.run(["git", "-C", str(repo), *a], cwd=self.root, env=env, check=True, capture_output=True, text=True, **k).stdout.strip()
        config.TMP.mkdir(parents=True, exist_ok=True)
        repo, link = self.repository(b"acme\nproof")
        other, _ = self.repository(b"other")
        head, own = git("rev-parse", "HEAD"), retention.git_directory(link)
        alias, sym = self.root / "alias", self.root / "sym"
        alias.symlink_to(link); shutil.copytree(repo, sym)
        (sym / ".git").rename(self.root / "sym-store"); (sym / ".git").symlink_to("../sym-store")
        class Box(os.PathLike):
            __fspath__ = lambda _self: str(link)
        with patch.dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other)):
            for target in (link, Path(os.path.relpath(link)), alias, Box()):
                with verification_checkout.opened(target, head, "origin/main") as wd:
                    self.assertTrue(wd and wd.resolve().is_relative_to(config.TMP.resolve()))
                self.assertEqual(list(config.TMP.iterdir()), [])
        with patch.object(gitcall, "checkout_layout", side_effect=AssertionError), verification_checkout.opened(sym, head, "origin/main") as wd:
            self.assertEqual((wd, list(config.TMP.iterdir())), (None, []))
        real_common, real_ids, real_layout = retention.common_directory, verification_checkout._repository_ids, gitcall.checkout_layout
        for path in (link / ".git", own / "commondir"):
            saved = self.root / "saved-link"
            with patch.object(retention, "common_directory", side_effect=lambda c, p=path: (v := real_common(c), p.rename(saved), p.symlink_to(saved))[0]), \
                    verification_checkout.opened(link, head, "origin/main") as wd:
                self.assertEqual((wd, list(config.TMP.iterdir())), (None, []))
            path.unlink(); saved.rename(path)
        def during(work):
            with patch.object(verification_checkout, "_repository_ids", side_effect=lambda *a, **k: (v := real_ids(*a, **k), work())[0]), \
                    verification_checkout.opened(link, head, "origin/main") as wd:
                return wd is not None, list(config.TMP.iterdir())
        if real_layout(link)[3][0][2] is not None:
            for work in (lambda: [git("hash-object", "-w", "--stdin", input=f"blob {n}") for n in range(20)],
                         lambda: (git("branch", "acme-tmp"), git("branch", "-D", "acme-tmp"))):
                self.assertEqual(during(work)[0], True)
            self.assertEqual(list(config.TMP.iterdir()), [])
        self.assertEqual(during(lambda: ((p := repo / ".git/refs").rename(s := self.root / "previous-refs"), shutil.copytree(s, p))), (False, []))
        snap, other_snap = real_layout(link), real_layout(other)
        for outcomes in ([None], [other_snap], [snap, None], [snap, other_snap]):
            with patch.object(gitcall, "checkout_layout", side_effect=outcomes), verification_checkout.opened(link, head, "origin/main") as wd:
                self.assertEqual((wd, list(config.TMP.iterdir())), (None, []))
        for exc in (record.StopRequested("stopped"), gitcall.Stopped("stopped")):
            for outcomes in ([exc], [snap, exc]):
                with patch.object(gitcall, "checkout_layout", side_effect=outcomes), self.assertRaises(type(exc)), verification_checkout.opened(link, head, "origin/main"):
                    pass
                self.assertEqual(list(config.TMP.iterdir()), [])


class UnderAnAsciiFilesystemEncoding(unittest.TestCase):
    def test_each_name_is_found_alike(self):
        env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
        encoding = subprocess.run([sys.executable, "-c", "import sys; print(sys.getfilesystemencoding())"],
                                  env=env, capture_output=True, text=True, check=True).stdout
        self.assertEqual(encoding.strip(), "ascii")
        child = subprocess.run([sys.executable, "-B", __file__, "RepositoryPathBytes"], env=env,
                               capture_output=True, text=True)
        self.assertEqual(child.returncode, 0, child.stderr)


if __name__ == "__main__":
    unittest.main()
