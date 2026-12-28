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

    def test_a_pass_uses_the_pinned_targets_line_and_the_next_the_moved_ones(self):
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
