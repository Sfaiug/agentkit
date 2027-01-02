"""A linked worktree excludes build junk in its checkout's shared file under the C locale."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import SHM, Sandbox
from agentkit import browser, config, gc, gitcall, orch, record as run_record, retention, worktrees


class ExcludePath(unittest.TestCase):
    def test_linked_worktree_under_ascii(self):
        for encoding in ("ascii:surrogateescape", "utf-8"):
            with self.subTest(stdout=encoding):
                self.check_exclude(encoding)

    def check_exclude(self, encoding):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        repo = root / os.fsdecode("acme-\ufffd".encode())
        wt = root / "linked"
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0", PYTHONIOENCODING=encoding)

        def git(cwd, *args):
            subprocess.run(["git", "-C", cwd, *args], env=env, check=True)

        git(root, "init", "-q", repo)
        git(repo, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
            "commit", "-qm", "initial", "--allow-empty")
        git(repo, "worktree", "add", "-q", "--detach", wt)
        exclude = repo / ".git/info/exclude"
        exclude.write_bytes(b"local.txt\n*.pyc")

        def prepare():
            subprocess.run([sys.executable, "-B", "-c", """
import sys
from pathlib import Path
from agentkit import gitcall
assert sys.getfilesystemencoding() == "ascii"
gitcall.exclude_junk(Path(sys.argv[1]), gitcall.logger(Path(sys.argv[2])))
""", wt, root], cwd=REPO, env=env, check=True, stdout=subprocess.PIPE)

        prepare()
        first = exclude.read_bytes()
        self.assertTrue(first.startswith(b"local.txt\n*.pyc\n"))
        self.assertEqual(first.splitlines().count(b"*.pyc"), 1)
        for name in ("local.txt", "__pycache__/item", "node_modules/item.js"):
            (wt / name).parent.mkdir(exist_ok=True)
            (wt / name).touch()
            git(wt, "check-ignore", "-q", name)
        prepare()
        self.assertEqual(exclude.read_bytes(), first)
        log = (root / "log.txt").read_bytes()
        self.assertEqual(log.count(b"excluded build junk in "), 1)
        self.assertIn(rb"acme-\xef\xbf\xbd/.git/info/exclude", log)
        self.assertIn(b"__pycache__/", log)

    def test_carriage_return_rules_stay_intact_and_embedded_cr_still_excludes_junk(self):
        cases = (
            (b"local.env\r", ("local.env", "a.pyc", "__pycache__/item"), b"local.env\r\n#"),
            (b"*.pyc\r*.swp\n", ("a.pyc", "a.swp"), b"*.pyc\r*.swp\n#"),
            (b"local.env\r\n*.pyc\r\n", ("local.env", "a.pyc", "a.swp"),
             b"local.env\r\n*.pyc\r\n#"),
            (b"\xef\xbb\xbf*.swp\n!fixtures/**\n", ("fixtures/.record.swp",),
             b"\xef\xbb\xbf*.swp\n!fixtures/**\n#"),
        )
        for existing, ignored, prefix in cases:
            with self.subTest(existing=existing):
                root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
                env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
                env.update(HOME=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
                self.enterContext(patch.dict(os.environ, env, clear=True))
                subprocess.run(["git", "-C", root, "init", "-q"], check=True)
                exclude = root / ".git/info/exclude"
                exclude.write_bytes(existing)

                logs = []
                gitcall.exclude_junk(root, logs.append)
                after = exclude.read_bytes()
                self.assertTrue(after.startswith(prefix), after)
                for name in ignored:
                    (root / name).parent.mkdir(exist_ok=True)
                    (root / name).touch()
                    subprocess.run(["git", "-C", root, "check-ignore", "-q", name], check=True)
                if existing == b"local.env\r\n*.pyc\r\n":
                    self.assertEqual([line.removesuffix(b"\r") for line in after.split(b"\n")]
                                     .count(b"*.pyc"), 1)
                gitcall.exclude_junk(root, logs.append)
                self.assertEqual(exclude.read_bytes(), after)
                self.assertEqual(len(logs), 1)

    def test_only_the_requested_checkout_gets_excludes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.enterContext(patch.dict(os.environ, env, clear=True))

        def git(cwd, *args):
            subprocess.run(["git", "-C", cwd, *args], check=True)

        parent = root / "parent"
        child = parent / "child"
        linked = parent / "linked"
        git(root, "init", "-q", parent)
        git(parent, "init", "-q", child)
        git(child, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
            "commit", "-qm", "initial", "--allow-empty")
        git(child, "worktree", "add", "-q", "--detach", linked)

        parent_exclude = parent / ".git/info/exclude"
        child_exclude = child / ".git/info/exclude"
        parent_before = b"parent.txt\n"
        parent_exclude.write_bytes(parent_before)
        inherited = {
            "GIT_DIR": str(parent / ".git"),
            "GIT_WORK_TREE": str(parent),
            "GIT_COMMON_DIR": str(parent / ".git"),
        }

        for label, target in (("checkout", child), ("linked", linked)):
            with self.subTest(valid=label), patch.dict(os.environ, inherited):
                child_exclude.write_bytes(b"local.txt\n*.pyc")
                logs = []
                gitcall.exclude_junk(target, logs.append)
                after = child_exclude.read_bytes()
                self.assertEqual(parent_exclude.read_bytes(), parent_before)
                self.assertTrue(after.startswith(b"local.txt\n*.pyc\n#"), after)
                self.assertEqual(after.splitlines().count(b"*.pyc"), 1)
                for pat in gitcall.EXCLUDED:
                    self.assertIn(pat.encode(), after.splitlines())
                self.assertEqual(len(logs), 1)
                self.assertIn(str(child_exclude), logs[0])
                gitcall.exclude_junk(target, logs.append)
                self.assertEqual(child_exclude.read_bytes(), after)
                self.assertEqual(len(logs), 1)

        for label, target in (("checkout", child), ("linked", linked)):
            with self.subTest(dubious=label), patch.dict(
                os.environ, {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}
            ):
                child_exclude.write_bytes(b"local.txt\n")
                logs = []
                with self.assertRaisesRegex(config.Error, "cannot exclude build junk"):
                    gitcall.exclude_junk(target, logs.append)
                self.assertEqual(child_exclude.read_bytes(), b"local.txt\n")
                self.assertEqual(parent_exclude.read_bytes(), parent_before)
                self.assertEqual(logs, [])

        (child / ".git").rename(root / "moved.git")
        for label, target, extra in (
            ("lost-clean", child, {}),
            ("lost-inherited", child, inherited),
            ("lost-linked", linked, {}),
        ):
            with self.subTest(case=label), patch.dict(os.environ, extra):
                logs = []
                with self.assertRaisesRegex(config.Error, "cannot exclude build junk"):
                    gitcall.exclude_junk(target, logs.append)
                self.assertEqual(parent_exclude.read_bytes(), parent_before)
                self.assertEqual(logs, [])

    def test_a_hidden_recovery_file_keeps_its_checkout_and_a_cache_does_not(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        repo, wt = root / "acme", root / "linked"

        def git(cwd, *args):
            return subprocess.run(["git", "-C", cwd, *args], check=True, text=True,
                                  stdout=subprocess.PIPE).stdout.strip()

        git(root, "init", "-q", "-b", "main", repo)
        (repo / "node_modules/pkg").mkdir(parents=True)
        (repo / "node_modules/pkg/committed.swp").write_bytes(b"tracked\n")
        git(repo, "add", "-f", "node_modules/pkg/committed.swp")
        git(repo, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
            "commit", "-qm", "initial")
        git(repo, "worktree", "add", "-q", "-b", "fix-api", wt)
        gitcall.exclude_junk(wt, lambda _: None)
        head = git(wt, "rev-parse", "HEAD")
        tracked = {"node_modules/pkg/committed.swp"}
        # Clean checkout with a tracked .swp stays removable.
        self.assertEqual(retention.clean_worktree(repo, wt, {}, gitcall.JUNK), head)
        self.assertIsNone(worktrees._extra_entry(wt, tracked))
        cases = (
            ("module.pyc", True),
            ("node_modules/pkg/index.js", True),
            ("__pycache__/module.pyc", True),
            (".draft.swp", False),
            ("node_modules/pkg/.tracked.swp", False),
            ("__pycache__/.draft.swp", False),
            (".pytest_cache/v/.draft.swp", False),
            ("sub/node_modules/pkg/.tracked.swp", False),
            ("node_modules/pkg/draft.swp/only.txt", False),
        )
        for name, disposable in cases:
            with self.subTest(name=name):
                target = wt / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"only copy")
                try:
                    self.assertEqual(git(wt, "status", "--porcelain"), "")
                    # the scheduled collector's proof, then normal completion's
                    self.assertEqual(retention.clean_worktree(repo, wt, {}, gitcall.JUNK),
                                     disposable and head)
                    self.assertIs(worktrees._junk_path(name), disposable)
                    self.assertIs(retention.disposable_path(name), disposable)
                    self.assertEqual(worktrees._extra_entry(wt, tracked),
                                     None if disposable else name)
                finally:
                    top = wt / Path(name).parts[0]
                    if top.name == "node_modules":
                        target.unlink()
                        if target.parent != wt / "node_modules/pkg":
                            shutil.rmtree(target.parent)
                    elif top.is_dir():
                        shutil.rmtree(top)
                    else:
                        top.unlink()
        # Any additional exclude-only pattern added to EXCLUDED is protected by the same rule.
        extra_swp = wt / "node_modules/pkg/.draft.swo"
        extra_swp.write_bytes(b"only copy")
        try:
            with patch.object(gitcall, "EXCLUDED", (*gitcall.EXCLUDED, "*.swo")):
                self.assertFalse(retention.clean_worktree(repo, wt, {}, gitcall.JUNK))
                self.assertFalse(worktrees._junk_path("node_modules/pkg/.draft.swo"))
                self.assertEqual(worktrees._extra_entry(wt, tracked), "node_modules/pkg/.draft.swo")
        finally:
            extra_swp.unlink()

    def test_cache_rules_match_only_the_right_entry_kind(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        repo = root / "acme"
        outside_dir = root / "outside-dir"
        outside_dir.mkdir()
        outside_file = outside_dir / "target.txt"
        outside_file.write_bytes(b"outside")
        os.utime(outside_dir, (1_000_000_000, 1_000_000_000))
        os.utime(outside_file, (1_000_000_000, 1_000_000_000))

        def git(cwd, *args):
            return subprocess.run(["git", "-C", cwd, *args], check=True, text=True,
                                  stdout=subprocess.PIPE).stdout.strip()

        git(root, "init", "-q", "-b", "main", repo)
        for rel in ("sub/tracked.txt", "notes.pyc/tracked.txt"):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text("base\n")
        git(repo, "add", ".")
        git(repo, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
            "commit", "-qm", "initial")
        head = git(repo, "rev-parse", "HEAD")

        wt = root / "wt-kinds"
        git(repo, "worktree", "add", "-q", "-b", "fix-kinds", wt)
        gitcall.exclude_junk(wt, lambda _: None)

        def clear(path):
            if path.is_symlink() or not path.is_dir():
                path.unlink()
            else:
                shutil.rmtree(path)
        # Positive controls: matching regular files and real cache dirs (including nested and links inside).
        positives = (
            ("file-pyc", lambda: (wt / "module.pyc").write_bytes(b"cache"), wt / "module.pyc"),
            ("file-ds", lambda: (wt / "sub/.DS_Store").write_bytes(b"cache"), wt / "sub/.DS_Store"),
            ("tracked-pyc-dir-file", lambda: (wt / "notes.pyc/temp.pyc").write_bytes(b"cache"),
             wt / "notes.pyc/temp.pyc"),
            ("pycache-file", lambda: ((wt / "__pycache__").mkdir(),
                                      (wt / "__pycache__/module.pyc").write_bytes(b"cache")),
             wt / "__pycache__"),
            ("node-modules-nested", lambda: ((wt / "node_modules/pkg").mkdir(parents=True),
                                             (wt / "node_modules/pkg/data.js").write_bytes(b"cache")),
             wt / "node_modules"),
            ("pytest-cache-dir", lambda: ((wt / ".pytest_cache/v").mkdir(parents=True),
                                          (wt / ".pytest_cache/v/lastfailed").write_bytes(b"cache")),
             wt / ".pytest_cache"),
            ("nested-cache-dir", lambda: ((wt / "sub/node_modules/pkg").mkdir(parents=True),
                                          (wt / "sub/node_modules/pkg/index.js").write_bytes(b"cache")),
             wt / "sub/node_modules"),
            ("empty-cache-dir", lambda: (wt / ".mypy_cache").mkdir(), wt / ".mypy_cache"),
            ("link-inside-cache", lambda: ((wt / "node_modules/.bin").mkdir(parents=True),
                                           (wt / "node_modules/.bin/tool").symlink_to(outside_file)),
             wt / "node_modules"),
            ("gitignore-in-cache", lambda: ((wt / "node_modules/pkg").mkdir(parents=True),
                                            (wt / "node_modules/pkg/.gitignore").write_bytes(b"*.log\n")),
             wt / "node_modules"),
        )
        for label, setup, entry in positives:
            with self.subTest(positive=label):
                setup()
                try:
                    self.assertEqual(retention.clean_worktree(repo, wt, {}, gitcall.JUNK), head)
                finally:
                    clear(entry)

        # Negative controls: wrong entry kinds, symlinks at the cache name, FIFOs, drafts, and nested .git entries.
        negatives = (
            ("file-node-modules", lambda: (wt / "node_modules").write_bytes(b"only copy"), wt / "node_modules"),
            ("file-pytest-cache", lambda: (wt / ".pytest_cache").write_bytes(b"only copy"), wt / ".pytest_cache"),
            ("nested-file-pycache", lambda: (wt / "sub/__pycache__").write_bytes(b"only copy"), wt / "sub/__pycache__"),
            ("dir-pyc-draft", lambda: ((wt / "draft.pyc").mkdir(),
                                       (wt / "draft.pyc/only.txt").write_bytes(b"only copy")), wt / "draft.pyc"),
            ("dir-ds-draft", lambda: ((wt / ".DS_Store").mkdir(),
                                      (wt / ".DS_Store/only.txt").write_bytes(b"only copy")), wt / ".DS_Store"),
            ("empty-dir-pyc", lambda: (wt / "empty.pyc").mkdir(), wt / "empty.pyc"),
            ("empty-dir-ds", lambda: (wt / ".DS_Store").mkdir(), wt / ".DS_Store"),
            ("tracked-pyc-dir-draft", lambda: (wt / "notes.pyc/only.txt").write_bytes(b"only copy"),
             wt / "notes.pyc/only.txt"),
            ("symlink-dir-rule", lambda: (wt / "node_modules").symlink_to(outside_dir), wt / "node_modules"),
            ("dangling-dir-rule", lambda: (wt / ".pytest_cache").symlink_to(root / "missing"), wt / ".pytest_cache"),
            ("symlink-file-rule", lambda: (wt / "module.pyc").symlink_to(outside_file), wt / "module.pyc"),
            ("symlink-ds-rule", lambda: (wt / ".DS_Store").symlink_to(outside_file), wt / ".DS_Store"),
            ("fifo-dir-rule", lambda: os.mkfifo(wt / "node_modules"), wt / "node_modules"),
            ("fifo-file-rule", lambda: os.mkfifo(wt / "module.pyc"), wt / "module.pyc"),
            ("fifo-in-cache", lambda: ((wt / "node_modules").mkdir(),
                                       os.mkfifo(wt / "node_modules/pipe")), wt / "node_modules"),
            ("swap-in-cache", lambda: ((wt / "node_modules/pkg").mkdir(parents=True),
                                       (wt / "node_modules/pkg/.tracked.swp").write_bytes(b"only copy")),
             wt / "node_modules"),
            ("swap-link-in-cache", lambda: ((wt / "node_modules/pkg").mkdir(parents=True),
                                            (wt / "node_modules/pkg/.tracked.swp").symlink_to(outside_file)),
             wt / "node_modules"),
            ("swap-dir-in-cache", lambda: (wt / "node_modules/pkg/draft.swp").mkdir(parents=True),
             wt / "node_modules"),
            ("git-dir-in-cache", lambda: (wt / "node_modules/pkg/.git").mkdir(parents=True),
             wt / "node_modules"),
            ("gitfile-in-cache", lambda: ((wt / "node_modules/pkg").mkdir(parents=True),
                                          (wt / "node_modules/pkg/.git").write_bytes(
                                              f"gitdir: {outside_dir}\n".encode())),
             wt / "node_modules"),
            ("git-link-in-cache", lambda: ((wt / "node_modules/pkg").mkdir(parents=True),
                                           (wt / "node_modules/pkg/.git").symlink_to(outside_dir)),
             wt / "node_modules"),
            ("git-dir-in-pycache", lambda: (wt / "__pycache__/.git").mkdir(parents=True),
             wt / "__pycache__"),
            ("git-dir-in-tracked", lambda: (wt / "sub/.git").mkdir(), wt / "sub/.git"),
        )
        tracked_kinds = {"sub/tracked.txt", "notes.pyc/tracked.txt"}
        for label, setup, entry in negatives:
            with self.subTest(negative=label):
                setup()
                try:
                    self.assertFalse(retention.clean_worktree(repo, wt, {}, gitcall.JUNK))
                    if label.startswith("git"):
                        self.assertTrue(worktrees._extra_entry(wt, tracked_kinds).endswith("/.git"))
                finally:
                    clear(entry)
        self.assertFalse(retention.disposable_path("node_modules/pkg/.git"))
        self.assertFalse(retention.disposable_path("node_modules/pkg/.git/HEAD"))
        self.assertFalse(worktrees._junk_path("node_modules/pkg/.git"))
        self.assertTrue(retention.disposable_path("node_modules/pkg/.gitignore"))
        self.assertEqual(outside_dir.lstat().st_atime_ns, 1_000_000_000 * 10**9)
        self.assertEqual(outside_file.lstat().st_atime_ns, 1_000_000_000 * 10**9)

        # Missing or unreadable lstat/directory evidence never grants permission.
        real_lstat = Path.lstat
        for name, exc in (("node_modules", PermissionError("denied")), ("module.pyc", FileNotFoundError("gone"))):
            target = wt / name
            (target.mkdir() if name == "node_modules" else target.write_bytes(b"cache"))
            try:
                def failing_lstat(path):
                    if path == target:
                        raise exc
                    return real_lstat(path)
                with self.subTest(unreadable=name), patch.object(Path, "lstat", failing_lstat):
                    self.assertFalse(retention.clean_worktree(repo, wt, {}, gitcall.JUNK))
            finally:
                clear(target)

        # A concurrent swap from a real cache directory to a regular file fails the re-check.
        swap = wt / "node_modules"
        (swap / "pkg").mkdir(parents=True)
        (swap / "pkg/data.js").write_bytes(b"cache")
        real_matches_blob = retention.matches_blob
        swapped = False

        def swap_during_hash(path, info, mode, oid):
            nonlocal swapped
            if not swapped:
                swapped = True
                shutil.rmtree(swap)
                swap.write_bytes(b"only copy")
            return real_matches_blob(path, info, mode, oid)

        try:
            with patch.object(retention, "matches_blob", side_effect=swap_during_hash):
                self.assertFalse(retention.clean_worktree(repo, wt, {}, gitcall.JUNK))
            self.assertEqual(swap.read_bytes(), b"only copy")
        finally:
            clear(swap)

    def test_lost_git_dir_after_path_lookup_is_not_recreated(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.enterContext(patch.dict(os.environ, env, clear=True))

        def git(cwd, *args):
            subprocess.run(["git", "-C", cwd, *args], check=True)

        for label in ("regular", "linked"):
            with self.subTest(checkout=label):
                checkout = root / label
                git(root, "init", "-q", checkout)
                target = checkout
                if label == "linked":
                    git(checkout, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
                        "commit", "-qm", "initial", "--allow-empty")
                    target = root / f"{label}-worktree"
                    git(checkout, "worktree", "add", "-q", "--detach", target)
                metadata = checkout / ".git"
                moved = root / f"{label}-moved"
                actual_git = gitcall.git

                def git_then_move(where, *args, **kwargs):
                    answer = actual_git(where, *args, **kwargs)
                    if args[-2:] == ("--git-path", "info/exclude"):
                        metadata.rename(moved)
                    return answer

                logs = []
                with patch.object(gitcall, "git", side_effect=git_then_move):
                    with self.assertRaisesRegex(config.Error, "cannot exclude build junk"):
                        gitcall.exclude_junk(target, logs.append)
                self.assertFalse(os.path.lexists(metadata))
                self.assertEqual(logs, [])

                # Once metadata is restored, a missing info/ inside it is still created.
                moved.rename(metadata)
                info = metadata / "info"
                if info.is_dir() and not info.is_symlink():
                    shutil.rmtree(info)
                elif os.path.lexists(info):
                    info.unlink()
                gitcall.exclude_junk(target, logs.append)
                self.assertTrue((metadata / "info/exclude").is_file())
                self.assertEqual(len(logs), 1)


class RecoveryCleanup(Sandbox):
    def setUp(self):
        self.real_time = time.time
        super().setUp(directory=SHM)
        self.stack.enter_context(patch.object(time, "time", self.real_time))
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.stack.enter_context(patch.dict(os.environ, {"AGENTKIT_GC_DISK_PERCENT": "100"}))
        self.stack.enter_context(patch.object(retention, "process_dirs", return_value=[]))
        self.stack.enter_context(patch.object(gc, "gc_due", return_value=True))
        self.stack.enter_context(patch.object(browser, "close_owned"))

    def test_settle_and_scheduled_gc_keep_nested_recovery_and_drop_cache(self):
        def git(cwd, *args):
            return subprocess.run(["git", "-C", str(cwd), *args], check=True, text=True,
                                  stdout=subprocess.PIPE).stdout.strip()

        repo = self.root / "acme"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        (repo / "tracked").write_text("base\n")
        git(repo, "add", ".")
        git(repo, "-c", "user.name=Acme", "-c", "user.email=acme@example.test", "commit", "-qm", "base")
        head = git(repo, "rev-parse", "HEAD")

        def receipt(name):
            directory, wt, branch = config.RUNS / name, config.WT / name, f"ak/{name}"
            directory.mkdir(parents=True)
            git(repo, "worktree", "add", "-q", str(wt), "-b", branch)
            gitcall.exclude_junk(wt, lambda _: None)
            now = self.real_time()
            run_record.save_state(directory, {
                "run_id": name, "title": name, "state": "pass", "verdict": "PASS",
                "repo": str(repo), "worktree": str(wt), "branch": branch, "base": "main",
                "delivery_sha": head, "merged": True, "launched_session": None,
                "started_at": now - 90, "finished_at": now - 60,
                "pid": 99999999, "process_identity": None, "reported": True, "rounds": 1,
            })
            return directory, wt, branch

        for mode in ("settle", "scheduled"):
            with self.subTest(mode=mode):
                fixtures = []
                for kind, leaf in (("recover", ".tracked.swp"), ("cache", "index.js")):
                    d, w, b = receipt(f"{mode}-{kind}")
                    p = w / "node_modules/pkg" / leaf
                    p.parent.mkdir(parents=True)
                    p.write_bytes(b"only copy")
                    self.assertEqual(git(w, "check-ignore", str(p)), str(p))
                    fixtures.append((d, w, b, p))
                for _ in range(2):
                    if mode == "settle":
                        for d, _, _, _ in fixtures:
                            worktrees.settle_run(run_record.read_state(d), d)
                    else:
                        gc.gc(lambda _: None, automatic=True)
                _, _, rec_branch, rec_file = fixtures[0]
                self.assertTrue(rec_file.is_file())
                self.assertEqual(rec_file.read_bytes(), b"only copy")
                self.assertEqual(git(repo, "rev-parse", "--verify", f"refs/heads/{rec_branch}"), head)
                _, cache_wt, cache_branch, _ = fixtures[1]
                self.assertFalse(cache_wt.exists())
                self.assertNotEqual(subprocess.run(
                    ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"refs/heads/{cache_branch}"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode, 0)

    def test_settle_and_scheduled_gc_keep_nested_git_and_drop_cache(self):
        def git(cwd, *args):
            return subprocess.run(["git", "-C", str(cwd), *args], check=True, text=True,
                                  stdout=subprocess.PIPE).stdout.strip()

        def make_repo(name, cleanup=None):
            repo = self.root / name
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            (repo / "tracked").write_text("base\n")
            if cleanup is not None:
                (repo / "AGENTS.md").write_text(f"---\ncleanup: {cleanup}\n---\n")
            git(repo, "add", ".")
            git(repo, "-c", "user.name=Acme", "-c", "user.email=acme@example.test", "commit", "-qm", "base")
            return repo, git(repo, "rev-parse", "HEAD")

        def receipt(repo, head, name):
            directory, wt, branch = config.RUNS / name, config.WT / name, f"ak/{name}"
            directory.mkdir(parents=True)
            git(repo, "worktree", "add", "-q", str(wt), "-b", branch)
            gitcall.exclude_junk(wt, lambda _: None)
            now = self.real_time()
            run_record.save_state(directory, {
                "run_id": name, "title": name, "state": "pass", "verdict": "PASS",
                "repo": str(repo), "worktree": str(wt), "branch": branch, "base": "main",
                "delivery_sha": head, "merged": True, "launched_session": None,
                "started_at": now - 90, "finished_at": now - 60,
                "pid": 99999999, "process_identity": None, "reported": True, "rounds": 1,
            })
            return directory, wt, branch

        separate = self.root / "separate-gitdir"
        separate.mkdir()
        for label, cleanup in (("plain", None), ("declared", "true")):
            repo, head = make_repo(f"acme-{label}", cleanup=cleanup)
            for mode in ("settle", "scheduled"):
                with self.subTest(cleanup=label, mode=mode):
                    fixtures = {}
                    for kind in ("repo", "gitfile", "cache"):
                        d, w, b = receipt(repo, head, f"{label}-{mode}-{kind}")
                        folder = w / "node_modules/pkg"
                        folder.mkdir(parents=True)
                        p = folder / "index.js"
                        p.write_bytes(b"only copy")
                        if kind == "repo":
                            git(folder, "init", "-b", "main", "-q")
                            git(folder, "add", p.name)
                            git(folder, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
                                "commit", "-qm", "local")
                        elif kind == "gitfile":
                            target = separate / f"{label}-{mode}"
                            git(folder, "init", "-b", "main", "-q", f"--separate-git-dir={target}")
                            self.assertTrue((folder / ".git").is_file())
                            git(folder, "add", p.name)
                            git(folder, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
                                "commit", "-qm", "local")
                        else:
                            (folder / ".gitignore").write_text("*.log\n")
                        self.assertEqual(git(w, "check-ignore", str(p)), str(p))
                        fixtures[kind] = (d, w, b, p)
                    if mode == "scheduled":
                        planned = {item["path"] for item in gc.gc_plan(automatic=True)
                                   if item["kind"] == "merged-worktree"}
                        self.assertNotIn(str(fixtures["repo"][1]), planned)
                        self.assertNotIn(str(fixtures["gitfile"][1]), planned)
                        self.assertIn(str(fixtures["cache"][1]), planned)
                    for _ in range(2):
                        if mode == "settle":
                            for d, _, _, _ in fixtures.values():
                                worktrees.settle_run(run_record.read_state(d), d)
                        else:
                            gc.gc(lambda _: None, automatic=True)
                    for kind in ("repo", "gitfile"):
                        run_dir, _, branch, p = fixtures[kind]
                        self.assertTrue(p.is_file())
                        self.assertEqual(git(p.parent, "show", "HEAD:index.js"), "only copy")
                        self.assertEqual(git(repo, "rev-parse", "--verify", f"refs/heads/{branch}"), head)
                        if cleanup is not None:
                            self.assertIs((run_dir / "cleanup.log").is_file(), mode == "settle")
                    _, cache_wt, cache_branch, _ = fixtures["cache"]
                    self.assertFalse(cache_wt.exists())
                    self.assertNotEqual(subprocess.run(
                        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet",
                         f"refs/heads/{cache_branch}"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode, 0)


if __name__ == "__main__":
    unittest.main()
