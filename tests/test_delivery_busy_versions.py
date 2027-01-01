"""versions._tidy skips git status for versions it already knows this pass must keep.

Offline throughout: a disposable repository and worktrees under a temporary HOME, with real
git worktree repair, status and remove calls observed through versions.git.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gc, versions  # noqa: E402


def run_git(where, *args):
    return subprocess.run(
        ["git", "-C", str(where), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.strip()


class BusyVersionsTidy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-busy-versions-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "acme",
            "GIT_AUTHOR_EMAIL": "acme@example.invalid",
            "GIT_COMMITTER_NAME": "acme",
            "GIT_COMMITTER_EMAIL": "acme@example.invalid",
        }))
        stack.enter_context(patch.object(config, "HOME", self.root / ".agentkit"))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, config.HOME / name.lower()))
        config.ensure_dirs()

        seed = self.root / "seed"
        seed.mkdir()
        run_git(seed, "init", "-q", "-b", "main")
        (seed / "bin").mkdir()
        (seed / "bin" / "ak").write_text("#!/bin/sh\n")
        (seed / "agentkit").mkdir()
        (seed / "agentkit" / "versions.py").write_text("# acme\n")
        (seed / "notes.txt").write_text("base\n")
        (seed / ".gitignore").write_text("ignored/\n")
        run_git(seed, "add", "-A")
        run_git(seed, "commit", "-q", "-m", "base")
        self.commit = run_git(seed, "rev-parse", "HEAD")

        repo = versions.repository()
        subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(repo)],
                       check=True, capture_output=True, timeout=60)
        self.versions_dir = config.HOME / versions.VERSIONS
        self.versions_dir.mkdir(parents=True, exist_ok=True)
        self.live = self.add_worktree(self.root / "agentkit")

    def add_worktree(self, path):
        run_git(versions.repository(), "worktree", "add", "--quiet", "--detach",
                "--lock", "--reason", versions.LOCKED, str(path), self.commit)
        return path

    def populate(self):
        """Create the fixture versions and return (entries_by_name, held_paths, targets)."""
        entries = {
            name: self.add_worktree(self.versions_dir / name)
            for name in ("v-busy", "v-busy-sibling", "v-child", "v-kept",
                         "v-prefix", "v-clean", "v-partial", "v-dirty", "v-failed",
                         "v-tracked", "v-ignored")
        }
        (entries["v-tracked"] / "notes.txt").write_text("edited\n")
        (entries["v-ignored"] / "ignored").mkdir()
        (entries["v-ignored"] / "ignored" / "output").touch()
        # partial checkout: only a tracked file missing (" D"), still removable
        (entries["v-partial"] / "notes.txt").unlink()
        # dirty checkout: untracked file keeps it
        (entries["v-dirty"] / "extra.txt").write_text("local\n")
        # failed status: corrupt index forces real git status to exit non-zero
        gitdir = Path(run_git(entries["v-failed"], "rev-parse", "--absolute-git-dir"))
        (gitdir / "index").write_bytes(b"cut")
        # kept rollback target linked at versions.keep_link()
        keep = versions.keep_link()
        keep.parent.mkdir(parents=True, exist_ok=True)
        keep.symlink_to(entries["v-kept"] / "bin" / "ak")
        # symlink initially targeting an unheld checkout, swung to a held one during status
        targets = {
            "free": self.add_worktree(self.root / "target-free"),
            "held": self.add_worktree(self.root / "target-held"),
        }
        raced = self.versions_dir / "v-raced"
        raced.symlink_to(targets["free"])
        entries["v-raced"] = raced

        held = {
            str(entries["v-busy"].resolve()),
            str(entries["v-child"].resolve() / "agentkit" / "versions.py"),
            str((self.versions_dir / "v-prefix-other").resolve()),
            str(targets["held"].resolve()),
        }
        return entries, held, targets

    def run_tidy(self, held, *, fail_repair=False, before_status=None, after_status=None):
        real_git = versions.git
        repairs, listed, statuses, removes = [], set(), {}, []

        def spy(where, *args):
            if args[:2] == ("worktree", "repair"):
                repairs.append(args[2:])
                if fail_repair:
                    return 1, "fatal: repair failed"
            elif "ls-files" in args:
                listed.add(where)
            elif "status" in args:
                if before_status is not None:
                    before_status(where)
                result = real_git(where, *args)
                statuses[Path(where)] = result
                if after_status is not None:
                    after_status(where)
                return result
            elif args[:2] == ("worktree", "remove"):
                removes.append(Path(args[-1]))
            return real_git(where, *args)

        with patch.object(sys, "platform", "linux"), \
                patch.object(gc, "tmp_processes", lambda: (held, None if held is None else {})), \
                patch.object(versions, "git", spy):
            versions.tidy(self.live)
        return repairs, listed, statuses, removes

    def test_hidden_untracked_work_skips_status_and_prevents_removal(self):
        run_git(versions.repository(), "config", "status.showUntrackedFiles", "no")
        plain, nested, space, link = trees = [
            self.add_worktree(self.versions_dir / name) for name in ("file", "nested", "space", "link")
        ]
        files = [plain / "extra.txt", nested / "new" / "extra.txt", space / " "]
        (nested / "new").mkdir()
        for file in files:
            file.touch()
        (link / "shortcut").symlink_to("notes.txt")

        _, listed, statuses, removes = self.run_tidy(set())
        self.assertEqual(statuses, {})
        self.assertEqual(removes, [])
        self.assertEqual(listed, set(trees))
        for file in [*files, link / "shortcut"]:
            file.unlink()

        # The next pass sees only clean trees, including one with an empty directory.
        _, _, statuses, removes = self.run_tidy(set())
        self.assertEqual(set(statuses), set(trees))
        self.assertEqual(set(removes), set(trees))

    def test_untracked_file_arriving_before_status_keeps_version(self):
        run_git(versions.repository(), "config", "status.showUntrackedFiles", "no")
        path = self.add_worktree(self.versions_dir / "v-late")
        _, listed, statuses, removes = self.run_tidy(
            set(), before_status=lambda tree: (tree / "late.txt").touch())
        self.assertEqual(statuses[path], (0, "?? late.txt"))
        self.assertEqual(listed, {path})
        self.assertEqual(removes, [])
        self.assertTrue((path / "late.txt").is_file())

    def test_protected_versions_skip_status_and_ordinary_removals_stay_unchanged(self):
        entries, held, targets = self.populate()

        def swing_link(path):
            if path == entries["v-raced"]:
                tmp = self.versions_dir / ".v-raced-swap"
                tmp.symlink_to(targets["held"])
                os.replace(tmp, path)

        repairs, listed, statuses, removes = self.run_tidy(held, after_status=swing_link)

        # repair runs first on live and every version path, including protected ones
        self.assertEqual(len(repairs), 1)
        self.assertEqual(
            set(repairs[0]),
            {str(self.live), *(str(path) for path in entries.values())},
        )
        protected = {entries[name] for name in ("v-busy", "v-child", "v-kept")}
        self.assertEqual(listed, set(entries.values()) - protected)
        self.assertEqual(set(statuses), listed - {entries["v-dirty"]})
        self.assertEqual(statuses[entries["v-raced"]], (0, ""))
        self.assertNotEqual(statuses[entries["v-failed"]][0], 0)

        # ordinary removals happen; dirty, failed-status, protected and raced-to-held stay
        removed = {"v-busy-sibling", "v-prefix", "v-clean", "v-partial", "v-ignored"}
        self.assertEqual({p.name for p in removes}, removed)
        self.assertEqual({p.name for p in self.versions_dir.iterdir()}, set(entries) - removed)
        self.assertEqual((entries["v-dirty"] / "extra.txt").read_text(), "local\n")
        self.assertEqual(entries["v-raced"].resolve(), targets["held"].resolve())
        self.assertTrue(targets["held"].is_dir())

    def test_unknown_process_snapshot_repairs_all_and_skips_every_status(self):
        entries, _, _ = self.populate()
        repairs, listed, statuses, removes = self.run_tidy(None)

        self.assertEqual(len(repairs), 1)
        self.assertEqual(
            set(repairs[0]),
            {str(self.live), *(str(path) for path in entries.values())},
        )
        self.assertEqual(listed, set())
        self.assertEqual(statuses, {})
        self.assertEqual(removes, [])
        self.assertEqual({p.name for p in self.versions_dir.iterdir()}, set(entries))

    def test_a_mac_has_no_proc_so_it_keeps_what_its_lsof_names_and_removes_the_rest(self):
        every = {"v-open", "v-started", "v-linked", "v-theirs", "v-idle"}
        for name in every:
            self.add_worktree(self.versions_dir / name)
        link = self.root / "jörg hn" / "ak-previous"
        link.parent.mkdir()
        link.symlink_to(self.versions_dir / "v-linked" / "bin" / "ak")
        real_run = versions.run

        def left(files, args="", code=0, failed=0, root=True):
            """The versions a Mac's tidy leaves, where its lsof and ps say that."""
            def run(cmd, *rest, **env):
                if sudo := cmd[:2] == ["sudo", "-n"]:
                    if not root:
                        return 1, "sudo: a password is required"
                    cmd = cmd[2:]
                if cmd[0] == "/usr/sbin/lsof":      # silent about another user's process but to root
                    return code, files + f"\np8\nfcwd\nn{self.versions_dir}/v-theirs" * sudo
                if cmd[0] == "/bin/ps":
                    return failed, args if "LC_ALL" in env else ascii(args)
                return (0, "") if cmd == ["true"] else real_run(cmd, *rest, **env)
            with patch.object(sys, "platform", "darwin"), patch.object(versions, "run", run):
                versions.tidy(self.live)
            return {path.name for path in self.versions_dir.iterdir()}

        self.assertEqual(left("p7\nn/", code=1), every)
        self.assertEqual(left("p7\nn/", failed=1), every)
        refused = ("nno more information", "nvnode: Operation not permitted",
                   "ncwd|rtd info error: Operation not permitted")
        for unread in (*refused, "nFD info error: Operation not permitted",
                       "lsof: PID 8 information error: Input/output error"):
            with self.subTest(unread):
                self.assertEqual(left(f"p7\nn/\n{unread}"), every)
        seen = f"p{os.getpid()}\nn/Users/acme/{config.HOME.name}/{versions.VERSIONS}"
        self.assertEqual(left(f"{seen}\nnFD info error: Operation not permitted"), every)
        # as lsof writes /Users/jörg/ACME\alex; no closed descriptor and, once it named the
        # folder of the versions, no file it was refused is one of theirs
        files = "\n".join([seen, "p7", "fcwd", r"n/Users/j\xc3\xb6rg/ACME\\alex/v-open/agentkit",
                           "nvnode: FD unavailable", "nlocalhost:22", *refused])
        args = f"python3 /Users/acme/v-started/bin/ak tick\npython3 {link} tick --bg"
        self.assertEqual(left(files, args), every - {"v-idle"})
        self.assertEqual(left(files, args, root=False), every - {"v-idle", "v-theirs"})

    def test_failed_repair_stops_before_any_status_or_removal(self):
        entries, held, _ = self.populate()
        repairs, listed, statuses, removes = self.run_tidy(held, fail_repair=True)

        self.assertEqual(len(repairs), 1)
        self.assertEqual(listed, set())
        self.assertEqual(statuses, {})
        self.assertEqual(removes, [])
        self.assertEqual({p.name for p in self.versions_dir.iterdir()}, set(entries))

    def test_symlink_loop_fails_closed_without_blocking_other_removals(self):
        clean = self.add_worktree(self.versions_dir / "v-clean")
        loop_a = self.versions_dir / "v-loop-a"
        loop_b = self.versions_dir / "v-loop-b"
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)

        _, _, statuses, removes = self.run_tidy(set())

        self.assertIn(clean, statuses)
        self.assertEqual(removes, [clean])
        self.assertEqual({p.name for p in self.versions_dir.iterdir()}, {"v-loop-a", "v-loop-b"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
