"""A branch merged onto its target keeps the target's lines first, as a rebase would.

A union-merged file (ATLAS's `migrations/ORDER`) reads the target's new lines before the
branch's, whether the run integrates by merge or the lander stacks it, and a merge that
conflicts still stops in progress for the conflict handling.  Offline: throwaway repos.
"""

from contextlib import ExitStack
import fcntl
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

    def test_leftovers_need_a_review_even_when_pinning_a_pr(self):
        for name in ("resume", "pr"):
            lp, _, _ = fixture.make_loop(self.root, self.wt)
            if name == "pr":
                lp.state.update(review_pr=fixture.URL, head_sha=lp.state["delivery_sha"])
            else:
                lp.state.update(verdict=None, review=None)
            self.advance()
            (self.wt / name).write_text("leftover")
            self.assertTrue(roundloop.integrate(lp, "origin/main"))
            self.assertEqual(run.git(self.wt, "show", f"HEAD:{name}"), "leftover")
            self.assertTrue(roundloop.current_review(lp))
            self.assertNotIn("rebased_from", lp.state["review"])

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

    def test_direct_land_locks_run_destination_and_scopes_linked_checkout_under_sibling_pin(self):
        expected = deliver.turn_path(self.lp, "origin/main")
        other = self.root / "other"
        run.git(self.root, "clone", str(self.owner), str(other))

        def check_locked():
            with expected.open("a") as probe:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True

        with patch.dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other)):
            before = dict(os.environ)
            self.assertNotEqual(deliver.turn_path(self.lp, "origin/main"), expected)
            self.assertTrue(deliver.land(self.lp, "origin/main", lambda: True, check_locked))
            self.assertEqual(dict(os.environ), before)
            self.assertEqual(gitcall.tool_env()["GIT_DIR"], before["GIT_DIR"])

        # A linked worktree integrates, checks and submits under its main checkout's pin.
        old = run.git(self.wt, "rev-parse", "HEAD")
        linked = self.root / "linked"
        run.git(self.wt, "branch", "-m", "other")
        run.git(self.wt, "worktree", "add", "-b", "ak/test", str(linked), old)
        lp, _, _ = fixture.make_loop(self.root, linked)
        tip = self.advance(**{"new.txt": "update"})
        delivered = []
        with patch.dict(os.environ, GIT_DIR=str(self.wt / ".git"), GIT_WORK_TREE=str(self.wt)):
            before = dict(os.environ)
            self.assertTrue(deliver.land(
                lp, "origin/main",
                lambda: roundloop.integrate(lp, "origin/main") and roundloop.final_check(lp, "origin/main"),
                lambda: delivered.append(run.git(linked, "rev-parse", "--show-toplevel")) or True))
            self.assertEqual(dict(os.environ), before)
            self.assertEqual(gitcall.tool_env()["GIT_DIR"], before["GIT_DIR"])
        self.assertEqual(delivered, [str(linked)])
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), old)
        self.assertEqual(run.git(linked, "rev-parse", "HEAD^"), tip)

    def test_direct_land_rejects_checkout_and_remote_switches_during_verify_wait_and_fetch(self):
        # Independent evidence for a checkout move during verify: sibling is neither fetched nor submitted.
        other = self.root / "other"
        run.git(self.root, "clone", str(self.owner), str(other))
        active = self.root / "active"
        active.symlink_to(self.wt)
        self.lp.wt = active
        self.lp.state.update(worktree=str(active), repo=str(active))

        def move_during_verify():
            archived = self.wt.rename(self.root / "archived")
            active.unlink()
            active.symlink_to(archived)
            other.rename(self.wt)
            return True

        sent = []
        with self.assertRaises(config.Error):
            deliver.land(self.lp, "origin/main", move_during_verify, lambda: sent.append(True) or True)
        self.assertEqual(sent, [])
        self.assertFalse((self.wt / ".git/FETCH_HEAD").exists())

        # Independent evidence for a symlink switch after the lock wait starts.
        wait_root = self.root / "wait-switch"
        _, owner, wt = fixture.make_repos(wait_root)
        sibling = wait_root / "other"
        run.git(wait_root, "clone", str(owner), str(sibling))
        lp, _, _ = fixture.make_loop(wait_root, wt)
        lp.wt = wait_root / "active"
        lp.wt.symlink_to(wt)
        lp.state.update(worktree=str(lp.wt))
        wanted = deliver.turn_path(lp, "origin/main")
        self.assertNotEqual(wanted, deliver.merge_lock_path(str(owner), "origin/main"))
        with wanted.open("a") as busy:
            fcntl.flock(busy, fcntl.LOCK_EX)
            write = lp.write

            def switch_on_wait():
                write()
                if lp.state.get("delivery_wait"):
                    link = wait_root / "next"
                    link.symlink_to(sibling)
                    link.replace(lp.wt)
                    fcntl.flock(busy, fcntl.LOCK_UN)

            with patch.object(lp, "write", switch_on_wait), self.assertRaises(config.Error):
                deliver.land(lp, "origin/main",
                             lambda: run.git(lp.wt, "rev-parse", "--show-toplevel") == str(wt),
                             lambda: sent.append("switched") or True)
        self.assertEqual(sent, [])
        self.assertFalse((sibling / ".git/FETCH_HEAD").exists())

        # A lost linked checkout inside a containing repo must not fall back to the outer repo.
        nest_root = self.root / "nested-loss"
        _, _, outer = fixture.make_repos(nest_root)
        inner = outer / "run"
        run.git(outer, "worktree", "add", "--detach", str(inner), "HEAD")
        lp, _, _ = fixture.make_loop(nest_root, inner)
        outer_fetch = outer / ".git/FETCH_HEAD"
        outer_fetch.unlink(missing_ok=True)
        with deliver.turn_path(lp, "origin/main").open("a") as busy:
            fcntl.flock(busy, fcntl.LOCK_EX)
            write = lp.write

            def lose_on_wait():
                write()
                if lp.state.get("delivery_wait"):
                    (inner / ".git").rename(nest_root / "moved")
                    fcntl.flock(busy, fcntl.LOCK_UN)

            with patch.object(lp, "write", lose_on_wait), \
                    patch.dict(os.environ, GIT_DIR=str(inner / ".git"), GIT_WORK_TREE=str(inner)), \
                    self.assertRaises(config.Error):
                deliver.land(lp, "origin/main", lambda: roundloop.final_check(lp, "origin/main"),
                             lambda: sent.append("lost") or True)
        self.assertEqual(sent, [])
        self.assertFalse(outer_fetch.exists())

        # Remote URL switched during verify, during the lock wait, or right after locked fetch.
        for phase in ("verify", "wait", "after"):
            with self.subTest(phase=phase):
                phase_root = self.root / f"remote-{phase}"
                _, phase_owner, phase_wt = fixture.make_repos(phase_root)
                lp, _, _ = fixture.make_loop(phase_root, phase_wt)
                different = phase_root / "different.git"
                run.git(phase_root, "clone", "--bare", str(phase_owner), str(different))
                start = deliver.turn_path(lp, "origin/main")

                def change_remote():
                    subprocess.run(["git", "remote", "set-url", "origin", str(different)],
                                   cwd=phase_wt, check=True)

                def verify():
                    if phase == "verify":
                        change_remote()
                    return True

                real_fetch = gitcall.fetch

                def rotate_fetch(*args, **kwargs):
                    result = real_fetch(*args, **kwargs)
                    if phase == "after":
                        change_remote()
                    return result

                with ExitStack() as stack:
                    if phase == "wait":
                        busy = stack.enter_context(start.open("a"))
                        fcntl.flock(busy, fcntl.LOCK_EX)
                        write = lp.write

                        def change_on_wait():
                            write()
                            if lp.state.get("delivery_wait"):
                                change_remote()
                                fcntl.flock(busy, fcntl.LOCK_UN)

                        stack.enter_context(patch.object(lp, "write", change_on_wait))
                    stack.enter_context(patch.object(gitcall, "fetch", rotate_fetch))
                    with self.assertRaises(config.Error):
                        deliver.land(lp, "origin/main", verify, lambda: sent.append(phase) or True)
                self.assertEqual(sent, [])
                self.assertNotEqual(deliver.turn_path(lp, "origin/main"), start)

    def test_direct_land_allows_valid_pin_for_raw_git_and_rejects_stale_core_worktree(self):
        sibling = self.root / "other"
        run.git(self.root, "clone", str(self.wt), str(sibling))
        tip = self.advance(fresh="update")
        sent = []

        def submit():
            raw = subprocess.check_output(["git", "rev-parse", "--show-toplevel"],
                                          cwd=self.wt).removesuffix(b"\n")
            sent.append((run.git(self.wt, "rev-parse", "--show-toplevel"), raw))
            return True

        with patch.dict(os.environ, GIT_WORK_TREE=str(self.wt)):
            before = dict(os.environ)
            self.assertEqual(run.git(self.wt, "rev-parse", "--show-toplevel"), str(self.wt))
            self.assertTrue(deliver.land(
                self.lp, "origin/main",
                lambda: roundloop.integrate(self.lp, "origin/main")
                and roundloop.final_check(self.lp, "origin/main"), submit))
            self.assertEqual(dict(os.environ), before)
            self.assertEqual(gitcall.tool_env()["GIT_WORK_TREE"], before["GIT_WORK_TREE"])
        self.assertEqual(sent, [(str(self.wt), os.fsencode(self.wt))])
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD^"), tip)
        self.assertFalse((sibling / "fresh").exists())

        # Stale core.worktree must be refused before any work even under an apparent caller pin.
        run.git(self.wt, "config", "core.worktree", str(sibling))
        with patch.dict(os.environ, GIT_WORK_TREE="."):
            before = dict(os.environ)
            self.assertEqual(run.git(self.wt, "rev-parse", "--show-toplevel"), str(self.wt))
            with self.assertRaisesRegex(config.Error, "core.worktree"):
                deliver.land(self.lp, "origin/main", self.fail, self.fail)
            self.assertEqual(dict(os.environ), before)
            self.assertEqual(gitcall.tool_env()["GIT_WORK_TREE"], ".")
            self.assertIsNone(gitcall.integration.get())


if __name__ == "__main__":
    unittest.main()
