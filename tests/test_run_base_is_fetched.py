"""agentkit: a new run is cut from its base as origin has it now, not from a stale local ref,
however the base is named and whatever the clone fetches."""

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
from agentkit import config, gc, gitcall, run


class Cut(Exception):
    """The worktree is where this test stops the run: its base is decided by then."""


class RunBaseIsFetched(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-run-base-fetched-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), config.SESSION_ENV: "", config.RUN_DIR_ENV: "",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0",
            "AK_MAX_RUNS": "0", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        for module, name, value in ((gc, "disk_pressure", False), (run, "launch_session", None)):
            self.stack.enter_context(patch.object(module, name, return_value=value))
        self.stack.enter_context(patch.object(gitcall, "gh", side_effect=AssertionError("GitHub")))
        config.ensure_dirs()
        self.cfg = config.load()
        self.origin = self.root / "acme.git"
        self.repo = self.root / "acme"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.git(self.root, "clone", "-q", str(self.origin), str(self.repo))
        self.seed = self.commit(self.repo, "seed")
        self.stale = self.commit(self.repo, "old")
        # someone else merges after this checkout last fetched: its `main` and `origin/main`
        # both still name `old`
        self.other = self.root / "other"
        self.git(self.root, "clone", "-q", str(self.origin), str(self.other))
        self.fresh = self.commit(self.other, "new")
        self.logs = []

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, cwd, message):
        self.git(cwd, "-c", "user.name=fixture", "-c", "user.email=fixture@localhost",
                 "commit", "-q", "--allow-empty", "-m", message)
        self.git(cwd, "push", "-q", "origin", "HEAD:main")
        return self.git(cwd, "rev-parse", "HEAD")

    def start(self, base=None, target=None, *, direct=False):
        directory = config.RUNS / f"fix-api-{base or 'default'}".replace("/", "-")
        directory.mkdir()
        task = directory / "task.md"
        task.write_text(f"---\nrepo: {self.repo}\n" + (f"base: {base}\n" if base else "")
                        + (f"target: {target}\n" if target else "")
                        + "---\n# Fix the API\n\n## Done when\n```bash\ntrue\n```\n")
        opts = {"--rounds": "1", "--no-worktree": direct, "--no-merge": True,
                "--exec": None, "--review": None}
        run.run_record.save_state(directory, {"repo": str(self.repo), "scratch": False, "contract": "checked"})  # settled by preflight
        with patch.object(run, "exclude_junk", side_effect=Cut), self.assertRaises(Cut):
            run.loop(self.cfg, directory, task, opts, self.logs.append)
        return run.run_record.read_state(directory)

    def cut(self, base=None, target=None):
        """The commit a fresh run's worktree is made from."""
        with patch.object(run, "make_worktree", side_effect=Cut) as make:
            self.start(base, target)
        return make.call_args.args[3]

    def test_base_and_branch_belong_to_the_saved_checkout(self):
        self.git(self.other, "switch", "-qc", "alternate")
        self.git(self.other, "update-ref", "refs/remotes/origin/main", self.seed)
        with patch.dict(os.environ, GIT_DIR=str(self.other / ".git")):
            self.assertEqual(self.cut(), self.fresh)
        self.git(self.other, "update-ref", "-d", "refs/remotes/origin/main")
        with patch.dict(os.environ, GIT_DIR=str(self.other / ".git")):
            state = self.start("main", direct=True)
        self.assertEqual((state["base_sha"], state["branch"]), (self.fresh, "main"))

    def test_a_local_branch_behind_origin_is_cut_from_origin(self):
        self.assertEqual(self.cut("main"), self.fresh)

    def test_a_base_named_in_full_is_cut_from_origin(self):
        self.assertEqual(self.cut("refs/heads/main"), self.fresh)
        # a branch called `origin/main` is that branch, not origin's main
        self.git(self.origin, "update-ref", "refs/heads/origin/main", self.seed)
        self.assertEqual(self.cut("refs/heads/origin/main"), self.seed)

    def test_a_single_branch_clone_fetches_a_base_it_does_not_follow(self):
        self.git(self.repo, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
        self.git(self.repo, "branch", "dev", self.stale)
        self.git(self.origin, "update-ref", "refs/heads/dev", self.fresh)
        self.assertEqual(self.cut("dev"), self.fresh)

    def test_the_default_base_is_fetched_before_it_is_read(self):
        self.git(self.repo, "remote", "set-head", "origin", "main")
        self.git(self.repo, "tag", "origin/main", self.seed)
        self.git(self.repo, "tag", self.fresh, self.seed)
        self.git(self.origin, "update-ref", "refs/heads/remotes/origin/main", self.stale)
        with patch.object(run, "fetch", wraps=run.fetch) as fetch:
            state = self.start()
        fetch.assert_called_once()
        self.assertEqual((state["base"], state["target"]), ("origin/main", "origin/main"))
        self.assertEqual(state["base_sha"], self.fresh)
        self.assertEqual(self.git(state["worktree"], "rev-parse", "HEAD"), self.fresh)

    def test_default_and_current_branch_keep_a_trailing_nonbreaking_space(self):
        branch = "main\u00a0"
        self.git(self.origin, "branch", branch, self.seed)
        self.git(self.origin, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        self.git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{branch}")
        self.git(self.repo, "switch", "-qc", branch)
        state = self.start(direct=True)
        self.assertEqual((state["target"], state["base_sha"], state["branch"]),
                         (f"origin/{branch}", self.seed, branch))

    def test_offline_the_default_is_the_cached_branch_even_with_both_tags(self):
        ref = "refs/remotes/origin/team/dev"
        self.git(self.repo, "update-ref", ref, self.stale)
        self.git(self.repo, "remote", "set-head", "origin", "team/dev")
        self.git(self.repo, "remote", "set-url", "origin", str(self.root / "gone.git"))
        for tag in ("origin/team/dev", ref):
            self.git(self.repo, "tag", tag, self.seed)
        with patch.dict(os.environ, GIT_DIR=str(self.other / ".git")):
            state = self.start()
        self.assertEqual((state["base"], state["target"]), ("origin/team/dev", "origin/team/dev"))
        self.assertEqual(state["base_sha"], self.stale)
        self.git(self.repo, "update-ref", "-d", ref)
        for spelling in ("origin/team/dev", ref):
            with self.assertRaises(config.Error):
                self.cut(spelling)

    def test_without_origin_the_current_branch_keeps_its_whole_name(self):
        self.git(self.repo, "remote", "remove", "origin")
        self.git(self.repo, "switch", "-qc", "origin/main", self.seed)
        for tag in ("HEAD", "origin/main"):
            self.git(self.repo, "tag", tag, self.stale)
        state = self.start(direct=True)
        self.assertEqual((state["base"], state["target"], state["branch"]), ("origin/main",) * 3)
        self.assertEqual(state["base_sha"], self.seed)
        self.git(self.repo, "switch", "-q", "main")
        state = self.start("origin/main")
        self.assertEqual(self.git(state["worktree"], "rev-parse", "HEAD"), self.seed)

    def test_a_default_branch_that_looks_like_a_full_ref_keeps_its_name(self):
        self.git(self.repo, "remote", "remove", "origin")
        self.git(self.repo, "branch", "team/dev", self.stale)
        label = "refs/heads/team/dev"
        self.git(self.repo, "switch", "-qc", label, self.seed)
        state = self.start(direct=True)
        self.assertEqual((state["base"], state["target"], state["branch"]), (label,) * 3)
        self.assertEqual(state["base_sha"], self.seed)
        state = self.start(label, label)
        self.assertEqual((state["base"], state["target"]), ("origin/team/dev",) * 2)
        self.assertEqual(state["base_sha"], self.stale)

    def test_a_short_local_branch_and_the_default_both_win_over_a_tag(self):
        self.git(self.repo, "remote", "remove", "origin")
        self.git(self.repo, "switch", "-qc", "team/dev")
        self.git(self.repo, "tag", "team/dev", self.seed)
        for base in (None, "refs/heads/team/dev", "team/dev"):
            with self.subTest(base=base):
                state = self.start(base)
                self.assertEqual(state["base_sha"], self.stale)
                self.assertEqual(self.git(state["worktree"], "rev-parse", "HEAD"), self.stale)

    def test_git_resolves_revision_expressions_after_the_fetch(self):
        self.git(self.repo, "remote", "set-head", "origin", "main")
        for ref in ("refs/tags/v1", "refs/remotes/upstream/main"):
            self.git(self.repo, "update-ref", ref, self.seed)
        revisions = ("refs/tags/v1", "tags/v1", "refs/remotes/upstream/main",
                     "remotes/upstream/main", self.seed)
        for ref in revisions:
            self.git(self.repo, "branch", ref, self.stale)
            self.git(self.repo, "tag", ref, self.stale)
        for rev in ("origin/HEAD@{0}", "origin/main~1", "refs/remotes/origin/main^", *revisions):
            with self.subTest(rev):
                state = self.start(rev, "main")
                expected = self.git(self.repo, "rev-parse", "--verify", f"{rev}^{{commit}}")
                self.assertEqual(state["base_sha"], expected)
                self.assertEqual(self.git(state["worktree"], "rev-parse", "HEAD"), expected)

    def test_the_default_base_is_origin_s_though_no_tracking_ref_names_it(self):
        self.git(self.repo, "checkout", "-q", "-b", "dev")
        self.git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        self.assertEqual(self.cut(), self.fresh)

    def test_a_checkout_whose_git_went_away_never_sets_the_repository_around_it(self):
        self.git(self.repo, "remote", "set-head", "origin", "--auto")
        self.git(self.repo, "remote", "set-head", "origin", "--delete")
        nested = self.repo / "beta"
        nested.mkdir()
        for inherited in ({}, {"GIT_DIR": str(self.repo / ".git")}):
            with patch.dict(os.environ, inherited), self.assertRaises(config.Error):
                gitcall.default_base(nested, self.logs.append)
        self.assertEqual(subprocess.run(["git", "-C", str(self.repo), "symbolic-ref", "-q",
                                         "refs/remotes/origin/HEAD"]).returncode, 1)

    def test_the_default_branch_is_asked_of_origin_as_the_caller_s_git_config_reaches_it(self):
        self.git(self.repo, "remote", "set-head", "origin", "--auto")
        self.git(self.repo, "remote", "set-head", "origin", "--delete")
        self.git(self.repo, "checkout", "-q", "-b", "dev")
        gone = self.root / "gone.git"
        self.git(self.repo, "remote", "set-url", "origin", str(gone))
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_VALUE_0": str(gone),
                                     "GIT_CONFIG_KEY_0": f"url.{self.origin}.insteadOf"}):
            self.assertEqual(gitcall.default_base(self.repo, self.logs.append), "origin/main")

    def test_the_target_is_fetched_beside_the_base(self):
        # the target's declared suite is read from origin/<target>: a stale one drops a check
        self.git(self.origin, "update-ref", "refs/heads/dev", self.stale)
        self.cut("dev", "main")
        self.assertEqual(self.git(self.repo, "rev-parse", "refs/remotes/origin/main"), self.fresh)

    def test_a_base_origin_does_not_have_is_the_local_branch_and_says_so(self):
        self.git(self.repo, "branch", "wip", self.stale)
        self.git(self.repo, "tag", "wip", self.seed)
        self.assertEqual(self.cut("wip"), self.stale)
        self.assertEqual([line for line in self.logs if line.startswith("WARN")],
                         ["WARN could not fetch wip from origin; basing this run on the local wip: "
                          "origin has no branch wip"])

    def test_a_base_on_origin_is_not_taken_for_a_branch_named_like_it(self):
        self.git(self.repo, "push", "-q", "origin", f"{self.stale}:refs/heads/origin/main")
        self.assertEqual(self.cut(), self.fresh)
        self.assertEqual(self.cut("origin/main"), self.fresh)

    def test_origin_s_branch_wins_over_a_tag_named_like_it(self):
        self.git(self.repo, "tag", "origin/main", self.stale)
        self.assertEqual(self.cut("main"), self.fresh)

    def test_offline_it_falls_back_to_the_local_ref_and_says_so(self):
        self.git(self.repo, "remote", "set-url", "origin", str(self.root / "gone.git"))
        self.git(self.repo, "branch", "origin/main", self.seed)
        self.assertEqual(self.cut("origin/main"), self.stale)
        self.assertEqual(self.cut("main"), self.stale)
        warned = [line for line in self.logs if line.startswith(
            "WARN could not fetch main from origin; basing this run on the local main: fatal: ")]
        self.assertEqual(len(warned), 1, self.logs)
        self.assertNotIn("\n", warned[0])

    def test_offline_a_base_named_in_full_falls_back_to_that_branch(self):
        self.git(self.repo, "remote", "set-url", "origin", str(self.root / "gone.git"))
        self.git(self.repo, "tag", "main", self.seed)
        self.assertEqual(self.cut("refs/heads/main"), self.stale)

    def test_a_failed_fetch_keeps_inline_settings_out_of_the_fallback_warning(self):
        private = "acme-unavailable-uploader"
        with patch.dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="remote.origin.uploadpack",
                        GIT_CONFIG_VALUE_0=private):
            self.assertEqual(self.cut("main"), self.stale)
        logs = "\n".join(self.logs)
        self.assertIn("basing this run on the local main", logs)
        self.assertNotIn(private, logs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
