"""A change cannot weaken the target's landing suite by rewriting its own tests: line.

Offline: local Git and real checks, isolated state and fake workers and wakes.
"""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lander import LanderFixture, ONCE, SUITE
from test_repo_suite import RepoSuiteFixture
from agentkit import config, deliver, gitcall, handback, land, record, roundloop, run


class FinalCheckFromTarget(RepoSuiteFixture, unittest.TestCase):
    def test_a_missing_target_object_cannot_drop_the_suite(self):
        self.commit("---\nusers: real\ntests: sh run.sh\n---\n")
        commit, tree, blob = self.git("rev-parse", "HEAD", "HEAD^{tree}", "HEAD:AGENTS.md").splitlines()
        self.git("update-ref", "refs/remotes/origin/main", commit)
        self.git("symbolic-ref", config.RULES_REF, "refs/remotes/origin/main")
        self.commit("---\ntests: none\n---\n")
        for ref in (commit, tree, config.RULES_REF):
            self.assertEqual(gitcall.with_suite(["true"], self.repo, ref=ref), ["true", "sh run.sh  # once"])
        for oid in (commit, tree, blob):
            path = self.repo / self.git("rev-parse", "--git-path", f"objects/{oid[:2]}/{oid[2:]}")
            held = path.rename(self.root / "held")
            try:
                self.assertEqual(self.git("rev-parse", "--verify", config.RULES_REF), commit)
                self.assertIsNone(gitcall.declared_at(self.repo, commit, "users"))
                for ref in (commit, config.RULES_REF, None):
                    with self.subTest(missing=oid, ref=ref), self.assertRaises(config.Error):
                        gitcall.with_suite(["true"], self.repo, "main", ref=ref)
            finally:
                held.rename(path)

    def test_a_replacement_cannot_substitute_the_checkouts_suite(self):
        self.commit("---\ntests: sh run.sh\n---\n")
        target = self.git("rev-parse", "HEAD")
        self.commit("---\ntests: none\n---\n")
        for suffix in ("", "^{tree}", ":AGENTS.md"):
            with self.subTest(object=suffix):
                oid = self.git("rev-parse", target + suffix)
                self.git("replace", oid, "HEAD" + suffix)
                self.assertEqual(gitcall.declared_suite(self.repo, ref=target), "sh run.sh")
                self.git("replace", "-d", oid)

    def test_only_a_regular_file_can_declare_tests(self):
        rules = self.repo / "AGENTS.md"
        other = self.root / "other.md"
        other.write_text("---\ntests: echo other project\n---\n")
        rules.symlink_to(other)
        self.assertIsNone(gitcall.declared_suite(self.repo))
        rules.unlink()
        # A link's own path can look like front matter even without following it.
        rules.symlink_to("---\ntests: echo link\n---\n")
        self.git("add", "AGENTS.md")
        self.git("commit", "-qm", "link")
        rules.unlink()
        rules.write_bytes(b"---\r\n  tests: echo local\r\n---\r\n")
        self.assertIsNone(gitcall.declared_at(self.repo, "HEAD", "tests"))
        self.assertEqual(gitcall.declared_suite(self.repo, ref="HEAD"), "echo local")

    def test_missing_ref_file_or_line_leaves_the_checkout_suite(self):
        self.git("commit", "--allow-empty", "-qm", "no file")
        self.commit("---\nusers: none\n---\n")
        (self.repo / "AGENTS.md").write_text("---\ntests: echo local\n---\n")
        for ref in ("missing", "missing^{tree}", "HEAD^", "HEAD~9", "HEAD:missing", "HEAD"):
            with self.subTest(ref=ref):
                self.assertIsNone(gitcall.declared_at(self.repo, ref, "tests"))
                self.assertEqual(gitcall.declared_suite(self.repo, ref=ref), "echo local")

    def test_only_a_missing_object_on_the_way_hides_a_missing_revision(self):
        (self.repo / "docs").mkdir()
        (self.repo / "docs/guide.md").write_text("guide\n")
        self.git("add", "docs")
        for suite in ("true", "false", "echo local"):
            self.commit(f"---\ntests: {suite}\n---\n")
        parent = self.git("rev-parse", "HEAD^")
        for name, unreadable, absent in (
                ("HEAD:docs", ["HEAD:docs/missing"], ["HEAD~9", "HEAD^2", "HEAD:missing"]),
                ("HEAD^{tree}", ["HEAD^{tree}", "HEAD:", "HEAD:missing"], ["HEAD~9", "HEAD^2", "HEAD^{/no: match}"]),
                ("HEAD^^{tree}", ["HEAD^^{tree}"], ["HEAD~9", "HEAD^2", "HEAD:missing"]),
                ("HEAD^", ["HEAD~2", "HEAD~9", "HEAD^^{tree}", "HEAD^{/no: match}", f"{parent}^{{commit}}"],
                 ["HEAD^2", "HEAD:missing", "HEAD:docs/missing"])):
            oid = self.git("rev-parse", name)
            path = self.repo / ".git/objects" / oid[:2] / oid[2:]
            held = path.rename(self.root / "held")
            for ref in unreadable:
                with self.subTest(missing=name, ref=ref), self.assertRaises(config.Error):
                    gitcall.declared_suite(self.repo, ref=ref)
            for ref in absent:
                with self.subTest(missing=name, ref=ref):
                    self.assertEqual(gitcall.declared_suite(self.repo, ref=ref), "echo local")
            held.rename(path)

    def test_a_fetch_during_the_read_only_changes_the_next_suite(self):
        self.commit("---\ntests: none\n---\n")
        self.git("checkout", "-qb", "fix-api")
        self.commit("---\ntests: echo local\n---\n")
        self.git("checkout", "-q", "main")
        self.commit("  ---\r\n  tests: echo updated\r\n---\r\n")
        self.git("update-ref", config.RULES_REF, "HEAD")
        self.commit("---\ntests: echo later\n---\n")
        self.git("checkout", "-q", "fix-api")
        env = {"GIT_DIR": str(self.repo / ".git"), "GIT_ICASE_PATHSPECS": "1"}
        git = gitcall.git

        def fetched(wt, *args, **kw):
            answer = git(wt, *args, **kw)
            if config.RULES_REF in args:
                self.git("update-ref", config.RULES_REF, "main")
            return answer

        with patch.object(gitcall, "git", side_effect=fetched):
            self.assertEqual(gitcall.declared_suite(self.root, ref=config.RULES_REF, env=env), "echo updated")
        self.assertEqual(gitcall.declared_suite(self.repo, ref=config.RULES_REF), "echo later")

    def test_target_none_does_not_fall_back_to_the_branch_suite(self):
        self.commit("---\ntests: none\n---\n")
        target = self.git("rev-parse", "HEAD")
        self.commit("---\ntests: false\n---\n")
        self.assertIsNone(gitcall.declared_suite(self.repo, ref=target))
        self.assertEqual(gitcall.with_suite(["true"], self.repo, ref=target), ["true"])

    def test_a_same_named_tag_cannot_stand_in_for_the_target(self):
        self.commit("---\ntests: none\n---\n")
        self.git("tag", "origin/main")
        self.git("tag", "refs/remotes/origin/main")
        self.commit("---\ntests: false\n---\n")
        self.assertEqual(gitcall.declared_suite(self.repo, "main"), "false")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("---\ntests: none\n---\n")
        for target in ("main", "origin/main"):
            self.assertEqual(gitcall.declared_suite(self.repo, target), "false")

    def test_a_target_git_cannot_read_leaves_the_checkouts_suite(self):
        self.commit("---\ntests: false\n---\n")
        for failure in (gitcall.Stopped("fixture: git timed out"), FileNotFoundError("git")):
            with patch.object(gitcall, "git", side_effect=failure):
                self.assertEqual(gitcall.declared_suite(self.repo, "main"), "false")

    def test_branch_declaring_true_fails_the_targets_landing_check(self):
        self.add_origin()
        self.commit("---\ntests: false\n---\n# acme\n")
        self.git("push", "-q", "-u", "origin", "main")
        self.git("checkout", "-q", "-b", "fix-api")
        self.commit("---\ntests: true\n---\n# acme\n")
        self.git("push", "-q", "-u", "origin", "fix-api")
        with patch.object(handback, "start_followups", return_value=None):
            state = self.launch("target-suite", ["test -d ."],
                                front="base: fix-api\ntarget: main\n", expected="waiting")
        self.assertEqual(self.finals(), [["test -d ."], ["false"]], self.gates)
        self.assertEqual(state["final_check"]["outcome"], "failed")
        self.assertEqual(state["final_check"]["where"], "landing")

    def test_final_check_and_evidence_use_the_integrated_target_tip(self):
        suite = "test -f AGENTS.md"
        self.add_origin()
        self.commit(f"---\ntests: {suite}\n---\n# acme\n")
        self.git("push", "-q", "-u", "origin", "main")
        self.git("checkout", "-q", "-b", "fix-api")
        (self.repo / "work.txt").write_text("work\n")
        self.git("add", "work.txt")
        self.git("commit", "-q", "-m", "work")

        def integrated_check(lp):
            self.assertTrue(run.integrate(lp, "origin/main"))
            self.git("checkout", "-q", "main")
            self.commit("---\ntests: test -f later.txt\n---\n# acme\n")
            self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD"))
            self.assertTrue(run.final_check(lp, "origin/main"))
            self.assertEqual(lp.state["final_check"]["suite"], suite)
            self.assertEqual(deliver.merge_body(lp, lp.state["final_check"]["sha"]),
                             ["--body", f"Suite-Passed-Tree: {lp.state['final_check']['tree_sha']}"])

        with patch.object(run, "merge", side_effect=integrated_check), \
                patch.object(roundloop, "fix_final_check", return_value=False), patch.object(handback, "start_followups", return_value=None):
            self.launch("pinned-final", ["test -d ."], from_branch="fix-api")
        self.assertEqual(self.finals(), [["test -d ."], [suite]], self.gates)

    def test_review_pr_uses_the_target_tip_fetched_before_checkout(self):
        suite = "test -f AGENTS.md"
        self.commit(f"---\ntests: {suite}\n---\n# acme\n")
        target = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", target)
        self.commit("---\ntests: true\n---\n# acme\n")
        head = self.git("rev-parse", "HEAD")
        directory = config.RUNS / "pinned-pr"
        directory.mkdir()
        info = {"state": "OPEN", "headRefOid": head, "baseRefName": "main",
                "title": "Mend the fence", "author": "fixture", "body": "Fixture PR"}
        checkout = run.make_worktree

        def another_runs_fetch(*args, **kwargs):
            result = checkout(*args, **kwargs)
            self.commit("---\ntests: test -f later.txt\n---\n# acme\n")
            self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD"))
            return result

        with patch.object(run, "pr_view", return_value=info), \
                patch.object(run, "checkout_for", return_value=self.repo), \
                patch.object(run, "fetch", return_value=(0, "")), \
                patch.object(run, "make_worktree", side_effect=another_runs_fetch), \
                patch.object(run, "post_review", return_value=True), \
                patch.object(run, "checks", return_value=(False, "fixture: no merge")), patch.object(run, "gh_json", return_value=(info, "")):
            state = run.review_pr(self.cfg, directory, "https://github.com/acme/acme/pull/1",
                                  {**self.opts, "--no-merge": True}, self.logs.append)
        self.assertEqual(state["state"], "pass", self.logs)
        self.assertEqual(self.rounds(), [[suite]])


class StackedSuiteFromTarget(LanderFixture, unittest.TestCase):
    def test_branch_declaring_true_cannot_skip_the_stack_check(self):
        directory = self.member(once="true", **{
            "AGENTS.md": "---\ntests: true\n---\n",
            "broken.txt": "branch breakage\n"})
        self.advance()
        land.check_line(self.turn)
        self.assertIn("fix", self.wait(directory))
        self.assertIn(SUITE, self.wait(directory)["fix"]["line"])
        self.assertEqual(self.checks[0][0], ["true", SUITE])
        self.assert_cleaned()

    def test_stacks_and_rebuilds_use_the_pinned_targets_line(self):
        first = self.member("api", **{"api.txt": "api\n"})
        red = self.member("client", joined=2, **{"broken.txt": "branch breakage\n"})
        later = self.member("later", joined=3, **{"later.txt": "later\n"})
        self.advance()
        stack = land._stack_member
        moved = []

        def another_runs_fetch(*args, **kwargs):
            result = stack(*args, **kwargs)
            if not moved:
                (self.repo / "AGENTS.md").write_text("---\ntests: test -f base.txt\n---\n# acme\n")
                self.commit("later line")
                run.git(self.repo, "push", "origin", "main")
                run.fetch(self.repo, "origin")
                moved.append(True)
            return result

        with patch.object(land, "_stack_member", side_effect=another_runs_fetch):
            land.check_line(self.turn)
        self.assertTrue(all(cmds == [ONCE, SUITE] for cmds, _, _ in self.checks), self.checks)
        self.assertIn("land", self.wait(first))
        self.assertIn("fix", self.wait(red))
        self.assertEqual(set(self.wait(later)), {"line", "joined"})
        # the first's own delivery finds the target moved and rejoins the line
        with record.record(first) as current:
            current["waiting_on"] = {"line": self.turn.name, "joined": 1}
        self.checks.clear()
        land.check_line(self.turn)
        self.assertTrue(all(cmds == [ONCE, "test -f base.txt"] for cmds, _, _ in self.checks), self.checks)
        self.assertIn("land", self.wait(later))
        self.assert_cleaned()

    def test_a_rebuild_over_the_lines_own_merge_keeps_the_pinned_targets_line(self):
        changed = {"AGENTS.md": "---\ntests: test -f api.txt\n---\n", "api.txt": "api\n"}
        first = self.member("api", **changed)
        red = self.member("client", joined=2, **{"broken.txt": "branch breakage\n"})
        later = self.member("later", joined=3, **{"later.txt": "later\n"})
        self.advance()
        fetch_target = land._fetch_target

        def merged_meanwhile(*args, **kwargs):
            if "land" in self.wait(first):
                self.advance(**{"work.txt": "work\n", **changed})
                with record.record(first) as current:
                    current.update(state="pass", merged=True)
                    current["review"]["tree_sha"] = current["waiting_on"]["land"]
            return fetch_target(*args, **kwargs)

        with patch.object(land, "_fetch_target", side_effect=merged_meanwhile):
            land.check_line(self.turn)
        self.assertTrue(record.read_state(first)["merged"])
        self.assertIn("fix", self.wait(red))
        self.assertIn("land", self.wait(later))
        self.assertTrue(all(cmds == [ONCE, SUITE, "test -f api.txt"] for cmds, _, _ in self.checks), self.checks)
        self.assert_cleaned()


if __name__ == "__main__":
    unittest.main()
