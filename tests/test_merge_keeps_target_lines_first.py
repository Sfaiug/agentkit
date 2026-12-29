"""A branch merged onto its target keeps the target's lines first, as a rebase would.

A union-merged file (ATLAS's `migrations/ORDER`) reads the target's new lines before the
branch's, whether the run integrates by merge or the lander stacks it, and a merge that
conflicts still stops in progress for the conflict handling.  Offline: throwaway repos.
"""

from contextlib import ExitStack
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_step as fixture
from agentkit import config, deliver, gitcall, land, roundloop, run

REAL_TARGET_FAILS = roundloop.target_fails


def commit(cwd, message, **files):
    for name, text in files.items():
        (cwd / name).write_text(text)
    run.git(cwd, "add", ".")
    run.git(cwd, "commit", "-m", message)


class TargetLinesFirst(unittest.TestCase):
    review_call = fixture.MergeStep.review_call

    def setUp(self):
        fixture.MergeStep.setUp(self)
        self.stack.enter_context(patch.object(config, "WT", self.root / "scratch"))
        config.WT.mkdir()
        _, self.owner, self.wt = fixture.make_repos(self.root)
        commit(self.owner, "union ORDER", **{".gitattributes": "ORDER merge=union\n",
                                             "ORDER": "old\n"})
        run.git(self.owner, "push", "origin", "main")
        run.git(self.wt, "fetch", "origin")
        run.git(self.wt, "merge", "--no-edit", "origin/main")    # the branch carries a merge
        commit(self.wt, "branch line", ORDER="old\nb\n")
        self.head = run.git(self.wt, "rev-parse", "HEAD")

    def advance(self, text):
        commit(self.owner, "target line", ORDER=text)
        run.git(self.owner, "push", "origin", "main")
        run.git(self.wt, "fetch", "origin")
        return run.git(self.wt, "rev-parse", "origin/main")

    def loop(self):
        lp, _, _ = fixture.make_loop(self.root, self.wt)
        lp.state["base_sha"] = run.git(self.wt, "merge-base", self.head, "origin/main")
        self.assertEqual(roundloop.how_to_integrate(lp), "merge")
        return lp

    def stacked(self, tip, opened):
        state = {"review": {"head_sha": self.head}, "merge_method": "squash",
                 "base_sha": run.git(self.wt, "merge-base", self.head, tip)}
        return land._stack_member(self.wt, state, tip, "origin/main", opened)

    def test_merged_union_lines_read_the_targets_first(self):
        tip = self.advance("old\nm\n")
        with ExitStack() as opened:
            scratch, text = self.stacked(tip, opened)
            self.assertFalse(text)
            stacked = run.git(scratch, "rev-parse", "HEAD^{tree}")
            self.assertEqual((scratch / "ORDER").read_text(), "old\nm\nb\n")
        self.assertTrue(run.integrate(self.loop(), "origin/main"))
        self.assertEqual((self.wt / "ORDER").read_text(), "old\nm\nb\n")
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD^{tree}"), stacked)
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD^1", "HEAD^2").split(), [self.head, tip])
        self.assertEqual(run.git(self.wt, "status", "--porcelain"), "")

    def test_a_conflicting_merge_stops_in_progress(self):
        commit(self.wt, "branch shared", shared="branch\n")
        self.head = run.git(self.wt, "rev-parse", "HEAD")
        commit(self.owner, "target shared", shared="target\n")
        tip = self.advance("old\nm\n")
        with ExitStack() as opened:
            scratch, text = self.stacked(tip, opened)
            self.assertIn("ERROR: merge of origin/main failed", text)
            self.assertTrue(gitcall.in_progress(scratch, "merge"))
        seen = []

        def resolve(lp, upstream, out, how, pinned, **_kw):
            seen.append((how, pinned, gitcall.in_progress(self.wt, "merge")))
            return False

        with patch.object(roundloop, "resolve_conflicts", side_effect=resolve):
            self.assertFalse(run.integrate(self.loop(), "origin/main"))
        self.assertEqual(seen, [("merge", tip, True)])

    def test_git_merge_still_makes_the_commit(self):
        # its hooks and signing apply as to any merge: a hook refusing it keeps the head
        tip = self.advance("old\nm\n")
        hook = self.wt / ".git" / "hooks" / "pre-merge-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.assertNotEqual(gitcall.merge(self.wt, tip)[0], 0)
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), self.head)

    def test_staged_work_is_refused_as_git_refuses_it(self):
        tip = self.advance("old\nm\n")
        (self.wt / "work.txt").write_text("staged\n")
        run.git(self.wt, "add", "work.txt")
        self.assertNotEqual(gitcall.merge(self.wt, tip)[0], 0)
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), self.head)
        self.assertEqual(run.git(self.wt, "show", ":work.txt"), "staged")


class ExactTargetLanding(unittest.TestCase):
    review_call = fixture.MergeStep.review_call

    def setUp(self):
        fixture.MergeStep.setUp(self)
        _, self.owner, self.wt = fixture.make_repos(self.root)
        self.lp, _, _ = fixture.make_loop(self.root, self.wt)
        self.stack.enter_context(patch.object(deliver, "prioritize"))

    def advance(self, **files):
        for name, text in files.items():
            (self.owner / name).write_text(text)
        run.git(self.owner, "add", ".")
        run.git(self.owner, "commit", "--allow-empty", "-m", "advance")
        run.git(self.owner, "push", "origin", "main")
        return run.git(self.owner, "rev-parse", "HEAD")

    def test_exact_tracking_ref_governs_final_check_integrate_and_land(self):
        older = self.lp.base_sha
        run.git(self.wt, "tag", "origin/main", older)
        run.git(self.wt, "tag", "refs/remotes/origin/main", older)
        branch = self.advance(**{"AGENTS.md": "---\ntests: test -f required.txt\n---\n"})
        run.git(self.wt, "fetch", "origin")

        self.assertTrue(roundloop.final_check(self.lp, "origin/main"))
        self.assertEqual(self.lp.state["target_sha"], branch)
        self.assertEqual(self.lp.state["final_check"]["suite"], "test -f required.txt")

        self.assertTrue(roundloop.integrate(self.lp, "origin/main"))
        self.assertEqual(self.lp.state["target_sha"], branch)
        self.assertEqual(self.lp.base_sha, branch)

        # Verified target still current proceeds even with an ancestor tag.
        delivered = []
        self.assertTrue(deliver.land(self.lp, "origin/main", lambda: True,
                                     lambda: delivered.append("ok") or True))
        self.assertEqual(delivered, ["ok"])
        self.assertEqual(self.lp.state["step"], "merge")

        # An advance during verification parks even when a tag points at the verified base.
        run.git(self.wt, "tag", "-f", "origin/main", branch)
        run.git(self.wt, "tag", "-f", "refs/remotes/origin/main", branch)
        delivered.clear()

        def verify_while_target_moves():
            self.advance()
            return True

        self.lp.state["step"] = "review"
        self.assertFalse(deliver.land(self.lp, "origin/main", verify_while_target_moves,
                                      lambda: delivered.append("bad") or True))
        self.assertEqual(delivered, [])
        self.assertEqual(self.lp.state["step"], "merge")
        self.assertEqual(self.lp.state["state"], "waiting")
        self.assertEqual(self.lp.state["waiting_on"], {"ref": "origin/main", "sha": branch})

    def test_missing_branch_cannot_use_tags_while_explicit_tip_and_stops_hold(self):
        base = self.lp.base_sha
        missing = "origin/missing"
        run.git(self.wt, "tag", missing, base)
        run.git(self.wt, "tag", f"refs/remotes/{missing}", base)

        self.assertTrue(roundloop.final_check(self.lp, missing))
        self.assertIsNone(self.lp.state["target_sha"])

        # A failing final_check on a missing branch reaches its fixer, never probing a tag.
        self.lp.once = ["test -f required.txt"]
        with patch.object(roundloop, "target_fails", side_effect=REAL_TARGET_FAILS), \
                patch.object(fixture.gate, "run_done_when",
                             return_value=(False, "$ test -f required.txt\n[exit 1]\n")), \
                patch.object(roundloop.handback, "start_followups", return_value="repair") as repair, \
                patch.object(roundloop, "fix_final_check", return_value=False) as fix:
            self.assertFalse(roundloop.final_check(self.lp, missing))
        repair.assert_not_called()
        fix.assert_called_once()
        self.assertIsNone(self.lp.state.get("waiting_on"))
        self.lp.once = []

        self.assertFalse(roundloop.integrate(self.lp, missing))
        self.assertTrue(self.lp.state["merge_failed"])
        self.assertEqual(self.lp.state["merge_note"],
                         f"{missing} does not exist on origin; nothing to merge into")

        branch = self.advance(**{"other.txt": "other\n"})
        run.git(self.wt, "fetch", "origin")
        self.assertTrue(roundloop.integrate(self.lp, missing, tip=branch))
        self.assertEqual(self.lp.state["target_sha"], branch)

        delivered = []
        with self.assertRaises(config.Error):
            deliver.land(self.lp, missing, lambda: True, lambda: delivered.append("bad") or True)
        self.assertEqual(delivered, [])

        self.lp.state["target_sha"] = None
        with patch.object(gitcall, "fetch", return_value=(0, "")), \
                patch.object(gitcall, "git", side_effect=gitcall.Stopped("git timed out")):
            with self.assertRaises(gitcall.Stopped):
                roundloop.integrate(self.lp, "origin/main")
            with self.assertRaises(gitcall.Stopped):
                roundloop.final_check(self.lp, "origin/main")
            with self.assertRaises(gitcall.Stopped):
                deliver.land(self.lp, "origin/main", lambda: True, lambda: True)


if __name__ == "__main__":
    unittest.main()
