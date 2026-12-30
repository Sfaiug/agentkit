"""A branch merged onto its target keeps the target's lines first, as a rebase would.

A union-merged file (ATLAS's `migrations/ORDER`) reads the target's new lines before the
branch's, whether the run integrates by merge or the lander stacks it, and a merge that
conflicts still stops in progress for the conflict handling.  Offline: throwaway repos.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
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

    def test_linked_integration_uses_real_history_and_leaves_the_sibling_alone(self):
        sibling, head = self.wt, self.lp.state["delivery_sha"]
        wt = self.root / "linked"
        run.git(sibling, "branch", "-m", "other")
        run.git(sibling, "worktree", "add", "-b", "ak/test", str(wt))
        lp, _, _ = fixture.make_loop(self.root, wt)
        tip = self.advance(fresh="present")
        run.git(wt, "fetch", "origin")
        run.git(wt, "replace", tip, lp.base_sha)
        graft = sibling / ".git/info/grafts"
        graft.write_text(f"{head} {tip}\n")
        lp.every = [f'test "$(git config acme.check)" = kept && git show {tip}:fresh && echo']
        with patch.dict(os.environ, GIT_DIR=str(sibling / ".git"), GIT_WORK_TREE=str(sibling),
                        GIT_COMMON_DIR=str(sibling / ".git"), GIT_INDEX_FILE=str(sibling / ".git/index"),
                        GIT_OBJECT_DIRECTORY=str(self.owner / ".git/objects"), GIT_GRAFT_FILE=str(graft),
                        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="acme.check", GIT_CONFIG_VALUE_0="kept"), \
                patch.object(fixture.gate, "run_done_when", fixture.REAL_DONE_WHEN):
            before = dict(os.environ)
            self.assertRaisesRegex(config.Error, "grafts", roundloop.integrate, lp, "origin/main")
            self.assertFalse((wt / "fresh").exists())
            graft.unlink()
            self.assertTrue(roundloop.integrate(lp, "origin/main"))
            self.assertEqual(dict(os.environ), before)
            self.assertEqual(gitcall.tool_env()["GIT_DIR"], before["GIT_DIR"])
        self.assertEqual(run.git(sibling, "rev-parse", "HEAD"), head)
        self.assertEqual(run.git(sibling, "status", "--porcelain"), "")
        self.assertEqual(run.git(wt, "rev-parse", "HEAD^"), tip)
        self.assertEqual((wt / "fresh").read_text(), "present")
        self.assertIn("present", (lp.round_dir / "donewhen.log").read_text().splitlines())

    def test_separate_storage_must_name_this_root_and_can_borrow_objects(self):
        tip, storage = self.advance(fresh="present"), self.root / "storage"
        wt = self.wt.rename(self.root / os.fsdecode(b"acme\n\xff "))
        run.git(wt, "init", "--separate-git-dir", str(storage))
        self.wt.mkdir()
        with patch.dict(os.environ, GIT_ALTERNATE_OBJECT_DIRECTORIES=str(self.owner / ".git/objects")):
            self.assertRaises(config.Error, roundloop.integrate, self.lp, "origin/main", tip=tip)
            (self.wt / ".git").write_bytes((wt / ".git").read_bytes())
            self.assertRaises(config.Error, roundloop.integrate, self.lp, "origin/main", tip=tip)
            self.lp.wt = wt
            self.assertEqual(run.git(wt, "rev-parse", "HEAD"), self.lp.state["delivery_sha"])
            run.git(wt, "config", "core.worktree", os.path.relpath(wt, storage))
            self.assertTrue(roundloop.integrate(self.lp, "origin/main", tip=tip))
        self.assertEqual(run.git(wt, "rev-parse", "HEAD^"), tip)
        self.assertEqual((wt / "fresh").read_text(), "present")

    def test_hooks_discover_their_own_roots_and_pins_cannot_mask_a_stale_root(self):
        tip, wt = self.advance(fresh="present"), self.wt
        (wt / "src").mkdir()
        top, old = self.root / "top", self.lp.state["delivery_sha"]
        read = gitcall._read_git

        def redirect(*args):
            paths = read(*args)
            subprocess.check_call(["git", "-C", wt, "config", "core.worktree", self.owner])
            return paths

        for method, hook, pin in (("squash", "pre-rebase", "."), ("merge", "pre-merge-commit", str(wt))):
            lp, _, _ = fixture.make_loop(self.root, wt)
            lp.state["merge_method"] = method
            path = wt / ".git/hooks" / hook
            path.write_text("#!/bin/sh\ngit -C src rev-parse --show-toplevel >../top && "
                            f"git -C ../owner tag {hook}\n")
            path.chmod(0o755)
            with patch.dict(os.environ, GIT_WORK_TREE=pin):
                with patch.object(gitcall, "_read_git", redirect):
                    self.assertRaises(config.Error, roundloop.integrate, lp, "origin/main")
                self.assertRaises(config.Error, roundloop.integrate, lp, "origin/main")
                self.assertFalse(top.exists())
                self.assertEqual(run.git(wt, "rev-parse", "HEAD"), old)
                run.git(wt, "config", "--unset", "core.worktree")
                self.assertTrue(roundloop.integrate(lp, "origin/main"))
                self.assertEqual(os.environ["GIT_WORK_TREE"], pin)
            self.assertEqual(top.read_bytes(), os.fsencode(wt) + b"\n")
            self.assertEqual(run.git(self.owner, "tag", "-l", hook), hook)
            self.assertEqual(run.git(wt, "tag"), "")
            self.assertEqual(run.git(self.owner, "rev-parse", "HEAD"), tip)
            self.assertEqual(run.git(wt, "rev-parse", "HEAD^" if method == "squash" else "HEAD^2"), tip)
            self.assertEqual((wt / "fresh").read_text(), "present")
            top.unlink()
            run.git(wt, "reset", "--hard", old)

    def test_never_take_over_another_operation(self):
        wt, old = self.wt, self.lp.state["delivery_sha"]
        tip = self.advance(**{"work.txt": "conflict"})
        run.git(wt, "fetch", "origin")

        def start_merge(git, cwd, env, timeout):
            self.assertEqual(subprocess.call(["git", "-C", wt, "merge", "--no-commit", tip], env=env), 1)
            return env

        with patch.object(roundloop, "execute") as fixer:
            self.assertEqual(run.git_out(wt, "rebase", tip)[0], 1)
            self.assertRaises(config.Error, roundloop.integrate, self.lp, "origin/main")
            self.assertTrue(gitcall.in_progress(wt, "rebase"))
            run.git(wt, "rebase", "--abort")
            with patch.object(gitcall, "merge_config", start_merge):
                self.assertRaises(config.Error, roundloop.integrate, self.lp, "origin/main")
            fixer.assert_not_called()
        self.assertTrue(gitcall.in_progress(wt, "merge"))
        self.assertEqual(run.git(wt, "rev-parse", "HEAD"), old)
        self.assertIn("<<<<<<<", (wt / "work.txt").read_text())

    def test_conflict_must_still_be_ours_at_fixer_and_abort(self):
        self.advance(**{"work.txt": "conflict"})
        wt, head = self.wt, self.lp.state["delivery_sha"]

        def log(line):
            if "conflict round" in line:
                subprocess.check_call(["git", "-C", wt, "rebase", "--abort"])

        with patch.object(self.lp, "log", log), patch.object(roundloop, "execute") as fixer:
            self.assertRaises(config.Error, roundloop.integrate, self.lp, "origin/main")
            fixer.assert_not_called()

        def interrupted(*args):
            subprocess.check_call(["git", "-C", wt, "rebase", "--abort"])
            self.assertEqual(subprocess.call(["git", "-C", wt, "rebase", "origin/main"]), 1)
            raise run.Killed("interrupted")

        with patch.object(roundloop, "execute", interrupted):
            self.assertRaises(config.Error, roundloop.integrate, self.lp, "origin/main")
        self.assertTrue(gitcall.in_progress(wt, "rebase"))
        self.assertIn("<<<<<<<", (wt / "work.txt").read_text())
        self.assertEqual(run.git(wt, "rev-parse", "ak/test"), head)

    def test_resolved_branch_cannot_change_while_keeping_review(self):
        self.lp.state["merge_method"] = "merge"
        self.advance(fresh="present")
        wt = self.wt

        def switch(line):
            if "review kept" in line:
                run.git(wt, "branch", "other")
                run.git(wt, "symbolic-ref", "refs/heads/alias", "refs/heads/other")

        run.git(wt, "symbolic-ref", "refs/heads/alias", "refs/heads/ak/test")
        run.git(wt, "symbolic-ref", "HEAD", "refs/heads/alias")
        with patch.object(self.lp, "log", switch):
            self.assertRaises(config.Error, roundloop.integrate, self.lp, "origin/main")
        self.assertEqual(run.git(wt, "symbolic-ref", "HEAD"), "refs/heads/other")
        self.assertIsNone(self.lp.state["review"])
        self.assertIsNone(fixture.record.read_state(self.lp.run_dir)["verdict"])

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
