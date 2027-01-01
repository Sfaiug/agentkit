"""The leftover sweep never commits a test sandbox. Entirely offline."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import gitcall, run


class NoSandboxCommit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-no-sandbox-commit-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull,
                                      "GIT_CONFIG_NOSYSTEM": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        run.git(self.repo, "init", "-b", "main")
        run.git(self.repo, "config", "user.name", "fixture")
        run.git(self.repo, "config", "user.email", "fixture@localhost")
        (self.repo / "app.py").write_text("value = 1\n")
        run.git(self.repo, "add", ".")
        run.git(self.repo, "commit", "-m", "baseline")
        self.logs = []

    def head(self):
        return run.git(self.repo, "rev-parse", "HEAD")

    def committed(self):
        out = run.git(self.repo, "show", "--name-only", "--pretty=format:", "HEAD")
        return [line for line in out.splitlines() if line.strip()]

    def write_sandbox(self, dirname, *files):
        for name in files:
            path = self.repo / dirname / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("sandbox\n")

    def sandbox_lines(self):
        return [line for line in self.logs if "untracked sandbox files uncommitted" in line]

    def test_sandbox_directory_is_not_committed(self):
        before = self.head()
        self.write_sandbox(".ak-test-acceptance-xyz", "stub/git", "stub/ssh")
        self.write_sandbox(".ak-test-phone-abc", "adapters/echo.sh")
        gitcall.commit_leftovers(self.repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(self.head(), before)
        self.assertTrue((self.repo / ".ak-test-acceptance-xyz" / "stub" / "git").exists())

    def test_only_the_force_added_log_is_committed_with_other_work(self):
        (self.repo / ".gitignore").write_text("*.log\noutput/\n")
        (self.repo / "output").touch()
        run.git(self.repo, "add", ".gitignore", "output")
        run.git(self.repo, "commit", "-m", "ignore logs")
        (self.repo / "output").unlink()
        (self.repo / "output").mkdir()
        (self.repo / "output/debug.log").write_text("noise\n")
        (self.repo / "output/example.log").write_text("example\n")
        run.git(self.repo, "add", "-f", "output/example.log")
        (self.repo / "app.py").write_text("value = 2\n")
        with gitcall.leftover_commit(self.repo) as (head, _index):
            self.assertEqual(run.git(self.repo, "show", f"{head}:output/example.log"), "example")
        gitcall.commit_leftovers(self.repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(self.committed(), ["app.py", "output", "output/example.log"])
        self.assertEqual(run.git(self.repo, "rev-parse", "HEAD^{tree}"), run.git(self.repo, "rev-parse", f"{head}^{{tree}}"))
        self.assertEqual(run.git(self.repo, "status", "--porcelain"), "")
        self.assertTrue((self.repo / "output/debug.log").exists())

    def test_only_selected_children_replace_a_link(self):
        (self.repo / "web").symlink_to("../shared")
        run.git(self.repo, "add", "web")
        run.git(self.repo, "commit", "-m", "link web")
        (self.repo / "web").unlink()
        self.write_sandbox("web", "index.js", "node_modules/a", "delivery.lock", "report.csv")
        artifacts = {"web/report.csv"}
        with gitcall.leftover_commit(self.repo, artifacts) as (head, _index):
            gitcall.commit_leftovers(self.repo, self.logs.append, artifacts, {"title": "fix api"})
        self.assertEqual(self.committed(), ["web", "web/index.js"])
        self.assertEqual(run.git(self.repo, "rev-parse", "HEAD^{tree}"), run.git(self.repo, "rev-parse", f"{head}^{{tree}}"))
        self.assertEqual(run.git(self.repo, "ls-files"), "app.py\nweb/index.js")

    def test_force_added_gitlink_and_its_updates_below_an_ignored_directory(self):
        (self.repo / ".gitignore").write_text("vendor/\n")
        run.git(self.repo, "add", ".gitignore")
        run.git(self.repo, "commit", "-m", "ignore vendor")
        lib = self.repo / "vendor/lib"
        run.git(self.repo, "init", "vendor/lib")
        for version in (2, 3):
            run.git(lib, "commit", "--allow-empty", "-m", "release", env=gitcall.STAMP)
            if version == 2:
                run.git(self.repo, "add", "-f", "vendor/lib")
            (self.repo / "app.py").write_text(f"value = {version}\n")
            with gitcall.leftover_commit(self.repo) as (head, _index):
                gitcall.commit_leftovers(self.repo, self.logs.append, set(), {"title": "fix api"})
            self.assertEqual(self.committed(), ["app.py", "vendor/lib"])
            self.assertEqual(run.git(self.repo, "rev-parse", "HEAD^{tree}"), run.git(self.repo, "rev-parse", f"{head}^{{tree}}"))
            self.assertEqual(run.git(self.repo, "rev-parse", "HEAD:vendor/lib"),
                             run.git(lib, "rev-parse", "HEAD"))

    def test_real_untracked_source_file_is_committed(self):
        (self.repo / "feature.py").write_text("new = True\n")
        gitcall.commit_leftovers(self.repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(self.committed(), ["feature.py"])
        self.assertEqual(self.sandbox_lines(), [])
        self.assertTrue(any("committed uncommitted executor changes" in line
                            for line in self.logs))

    def test_log_line_names_the_count(self):
        self.write_sandbox(".ak-test-acceptance-one", "a", "b")
        self.write_sandbox(".ak-test-acceptance-two", "c")
        self.write_sandbox(".ak-test-phone-three", "d")
        self.write_sandbox(".ak-test-smoke-four", "e")
        gitcall.commit_leftovers(self.repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(len(self.sandbox_lines()), 1)
        line = self.sandbox_lines()[0]
        self.assertIn("left 5 untracked sandbox files uncommitted", line)
        for name in (".ak-test-acceptance-one/a", ".ak-test-acceptance-one/b",
                     ".ak-test-acceptance-two/c"):
            self.assertIn(name, line)
        self.assertNotIn(".ak-test-phone-three/d", line)

    def test_check_ignore_skips_a_listed_but_ignored_path(self):
        (self.repo / ".gitignore").write_text("*.log\n")
        run.git(self.repo, "add", ".gitignore")
        run.git(self.repo, "commit", "-m", "ignore logs")
        (self.repo / "debug.log").write_text("noise\n")
        (self.repo / "feature.py").write_text("new = True\n")
        with patch.object(gitcall, "dirty_paths", return_value=["debug.log", "feature.py"]):
            gitcall.commit_leftovers(self.repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(self.committed(), ["feature.py"])

    def test_sweep_removes_a_killed_tests_sandbox(self):
        self.write_sandbox(".ak-test-smoke-xyz", "stub/git")
        (self.repo / "feature.py").write_text("new = True\n")
        gitcall.sweep_sandboxes(self.repo, self.logs.append)
        self.assertFalse((self.repo / ".ak-test-smoke-xyz").exists())
        self.assertTrue((self.repo / "feature.py").exists())
        self.assertTrue(any("removed test sandboxes" in line for line in self.logs))

    def test_ignored_sandbox_is_counted_in_the_log_line(self):
        (self.repo / ".gitignore").write_text(".ak-test-phone-*\n")
        run.git(self.repo, "add", ".gitignore")
        run.git(self.repo, "commit", "-m", "ignore phone sandboxes")
        before = self.head()
        self.write_sandbox(".ak-test-phone-xyz", "stub/git", "stub/ssh")
        gitcall.commit_leftovers(self.repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(self.head(), before)
        self.assertEqual(len(self.sandbox_lines()), 1)
        line = self.sandbox_lines()[0]
        self.assertIn("left 2 untracked sandbox files uncommitted", line)
        self.assertIn(".ak-test-phone-xyz/stub/git", line)
        self.assertIn(".ak-test-phone-xyz/stub/ssh", line)

    def test_ignored_sandbox_beside_real_work_commits_and_logs(self):
        (self.repo / ".gitignore").write_text(".ak-test-smoke-*\n")
        run.git(self.repo, "add", ".gitignore")
        run.git(self.repo, "commit", "-m", "ignore smoke sandboxes")
        self.write_sandbox(".ak-test-smoke-xyz", "stub/git")
        (self.repo / "feature.py").write_text("new = True\n")
        gitcall.commit_leftovers(self.repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(self.committed(), ["feature.py"])
        self.assertEqual(len(self.sandbox_lines()), 1)
        self.assertIn("left 1 untracked sandbox files uncommitted", self.sandbox_lines()[0])

    def test_nested_sandbox_shaped_name_still_commits(self):
        path = self.repo / "src" / ".ak-test-keep" / "note.txt"
        path.parent.mkdir(parents=True)
        path.write_text("real work\n")
        gitcall.commit_leftovers(self.repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(self.committed(), ["src/.ak-test-keep/note.txt"])
        self.assertEqual(self.sandbox_lines(), [])


if __name__ == "__main__":
    unittest.main()
