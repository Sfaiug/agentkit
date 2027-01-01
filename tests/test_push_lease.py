"""A passed run pushes its branch even when a merged PR used the name before.  Entirely offline.

Real throwaway git repos under a temp dir with a bare `origin`.  GitHub deletes a merged
PR's branch on origin, but a fetch that does not prune keeps the clone's tracking ref at
the old head, and `push --force-with-lease` then refused the next run with that name as
if another run had taken it (run 20260924-0634).  A name origin really carries under a
commit this run never pushed is still refused, whether it arrived before integration's
fetch or during the push; one origin took from this run stays its own, even unrecorded.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, deliver, gate, gitcall, record, roundloop, run
from fixtures.landing import landing
from test_merge_step import make_loop, make_repos


class PushLease(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-push-lease-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, self.root / name.lower()))
        stack.enter_context(patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        config.ensure_dirs()
        _, self.owner, self.wt = make_repos(self.root)

    def reuse_branch(self):
        # the earlier run pushed ak/test and merged; GitHub deleted the branch on origin
        run.git(self.wt, "push", "origin", "ak/test")
        run.git(self.owner, "push", "origin", "--delete", "ak/test")
        self.assertTrue(run.git(self.wt, "rev-parse", "--verify", "--quiet",
                                "refs/remotes/origin/ak/test", check=False))
        # this run reuses the name for work of its own
        run.git(self.wt, "reset", "--hard", "origin/main")
        (self.wt / "later.txt").write_text("later\n")
        run.git(self.wt, "add", ".")
        run.git(self.wt, "commit", "-m", "later work")
        lp, _, _ = make_loop(self.root, self.wt)
        return lp

    def test_a_name_a_merged_pr_used_pushes(self):
        lp = self.reuse_branch()
        self.assertTrue(landing(lp, lambda: run.push(lp)), lp.state.get("merge_note"))
        self.assertEqual(self.on_origin(), run.git(self.wt, "rev-parse", "HEAD"))
        self.assertEqual(run.git(self.wt, "rev-parse", "--abbrev-ref", "ak/test@{upstream}"), "origin/ak/test")
        self.assertFalse(run.git(self.wt, "config", "branch.ak/test.rebase", check=False))

    def test_the_branch_tracks_its_own_name_whatever_else_has_it(self):
        # a clone that fetches only main has no tracking ref, and a tag can share that ref's name
        for narrow, auto in ((False, "remote"), (True, "always")):
            with self.subTest(narrow=narrow):
                run.git(self.wt, "branch", "--set-upstream-to=origin/main", "ak/test")
                run.git(self.wt, "config", "branch.autoSetupRebase", auto)
                run.git(self.wt, "config", "branch.ak/test.rebase", "false")
                if narrow:
                    run.git(self.wt, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
                else:
                    run.git(self.wt, "tag", "origin/ak/test", "origin/main")
                lp, _, _ = make_loop(self.root, self.wt)
                self.assertTrue(run.push(lp), lp.state.get("merge_note"))
                self.assertEqual([run.git(self.wt, "config", f"branch.ak/test.{key}")
                                  for key in ("remote", "merge", "rebase")],
                                 ["origin", "refs/heads/ak/test", "true"])
                run.git(self.owner, "push", "origin", "--delete", "ak/test")
                run.git(self.wt, "update-ref", "-d", "refs/remotes/origin/ak/test")
                run.git(self.wt, "tag", "-d", "origin/ak/test", check=False)

    def test_a_commit_made_since_the_review_is_never_pushed(self):
        lp, _, _ = make_loop(self.root, self.wt)
        reviewed = run.git(self.wt, "rev-parse", "HEAD")
        # a tag named for the reviewed commit's ID, on another one
        run.git(self.wt, "tag", reviewed, run.git(self.wt, "commit-tree", "-m", "local build", "HEAD^{tree}"))
        for method in ("squash", "rebase"):
            for step in ("_origin_ready", "git_push"):      # right after the review's check, and at the push
                with self.subTest(method=method, step=step):
                    run.git(self.wt, "reset", "--hard", reviewed)
                    lp.state["merge_method"] = method
                    with patch.object(deliver, step, side_effect=self.draft_before(getattr(deliver, step))):
                        self.assertTrue(run.push(lp), lp.state.get("merge_note"))
                    self.assertNotEqual(run.git(self.wt, "rev-parse", "HEAD"), reviewed)
                    self.assertEqual((self.on_origin(), lp.state["delivery_sha"]), (reviewed, reviewed))

    def draft_before(self, real):
        def late(*args, **kw):
            run.git(self.wt, "commit", "--allow-empty", "-m", "draft")
            return real(*args, **kw)
        return late

    def test_a_commit_made_since_the_review_never_reaches_a_fork(self):
        lp, _, _ = make_loop(self.root, self.wt)
        reviewed = run.git(self.wt, "rev-parse", "HEAD")
        fork = self.root / "fork.git"
        run.git(self.root, "init", "--bare", str(fork))

        def gh(_cwd, *args, **_kw):
            if args[:2] == ("repo", "fork"):
                self.draft_before(run.git)(self.wt, "remote", "add", "fork", str(fork))
            return 0, "acme" if args[:2] == ("api", "user") else "https://github.com/acme/widgets/pull/1"

        with patch.object(gitcall, "gh", side_effect=gh):
            deliver.fork_and_pr(lp, "main", "acme/widgets", "READ")
        self.assertFalse(lp.state["merge_failed"], lp.state["merge_note"])
        self.assertEqual(self.on_origin(str(fork)), reviewed)
        self.assertEqual(run.git(self.wt, "rev-parse", "--abbrev-ref", "ak/test@{upstream}"), "fork/ak/test")

    def test_a_commit_made_since_the_review_never_reaches_a_pr(self):
        url = "https://github.com/acme/widgets/pull/1"
        reviewed, base = (run.git(self.wt, "rev-parse", ref) for ref in ("HEAD", "origin/main"))
        # as the PR is read, before the delivery is recorded, and at the push
        for step in ("pr_head", "git_push"):
            with self.subTest(step=step):
                run.git(self.wt, "reset", "--hard", reviewed)
                run.git(self.wt, "push", "--force", "origin", "origin/main:refs/heads/ak/test")
                lp, _, _ = make_loop(self.root, self.wt)
                lp.state.pop("delivery_sha")
                lp.state.update(head_sha=base, review_pr=url)
                current = {"state": "open", "base": {"ref": "main"}, "head": {
                    "sha": base, "ref": "ak/test", "repo": {"full_name": "acme/widgets", "clone_url":
                                                            run.git(self.wt, "remote", "get-url", "origin")}}}
                with patch.multiple(deliver, pr_head=lambda *_a, **_kw: current, wait_checks=lambda *_a: False,
                                    join_line=lambda _lp, _up, work: work()):
                    with patch.object(deliver, step, side_effect=self.draft_before(getattr(deliver, step))):
                        deliver.merge_own_pr(lp, url)
                self.assertNotEqual(run.git(self.wt, "rev-parse", "HEAD"), reviewed)
                self.assertEqual((self.on_origin(), lp.state["delivery_sha"]), (reviewed, reviewed))

    def stale_branch(self):
        lp = self.reuse_branch()
        del lp.state["delivery_sha"]
        run.git(self.owner, "push", "origin", "main:dev")
        run.git(self.wt, "config", "remote.origin.fetch", "+refs/heads/dev:refs/remotes/origin/dev")
        self.assertTrue(roundloop.integrate(lp, "origin/main"))
        self.assertTrue(run.git(self.wt, "rev-parse", "--verify", "refs/remotes/origin/ak/test"))
        return lp

    def test_direct_push_reuses_only_the_deleted_branch(self):
        lp = self.stale_branch()
        # ls-remote lists suffix matches too. A fetched tag also makes the short push source ambiguous.
        run.git(self.owner, "push", "origin", "main:refs/tags/ak/test",
                "main:refs/heads/other/refs/heads/ak/test")
        run.git(self.wt, "fetch", "origin", "tag", "ak/test")
        self.assertTrue(run.push(lp), lp.state.get("merge_note"))
        self.assertEqual(self.on_origin(), run.git(self.wt, "rev-parse", "HEAD"))

    def test_a_branch_on_the_fetch_remote_does_not_claim_the_pushurl(self):
        lp = self.stale_branch()
        self.take()
        target = self.root / "publish.git"
        run.git(self.root, "init", "--bare", str(target))
        run.git(self.wt, "remote", "set-url", "--push", "origin", str(target))
        self.assertTrue(run.push(lp), lp.state.get("merge_note"))
        self.assertEqual(self.on_origin(str(target)), run.git(self.wt, "rev-parse", "HEAD"))
        self.assertEqual(self.on_origin(), run.git(self.owner, "rev-parse", "HEAD"))

    def test_a_retry_leases_the_push_instead_of_destination(self):
        target = self.root / "publish.git"
        run.git(self.root, "init", "--bare", str(target))
        run.git(self.wt, "config", f"url.{target}.pushInsteadOf",
                run.git(self.wt, "remote", "get-url", "origin"))
        # A second rewrite would send ls-remote elsewhere. Git applies only the first on push.
        run.git(self.wt, "config", f"url.{self.root}/unused.git.insteadOf", str(target))
        lp, pushed = self.stopped_push(run.push, str(target))
        self.assertTrue(roundloop.integrate(lp, "origin/main"))
        self.assertNotEqual(run.git(self.wt, "rev-parse", "HEAD"), pushed)
        self.assertTrue(run.push(lp), lp.state.get("merge_note"))
        self.assertEqual(self.on_origin(str(target)), run.git(self.wt, "rev-parse", "HEAD"))

    def test_a_sibling_fetch_cannot_move_the_absence_lease(self):
        lp = self.stale_branch()
        push = deliver.git_push

        def racing(lp, *args):
            self.assertIn("--force-with-lease=ak/test:", args)
            self.take()
            run.git(self.wt, "fetch", "origin", "+refs/heads/ak/test:refs/remotes/origin/ak/test")
            return push(lp, *args)

        with patch.object(deliver, "git_push", side_effect=racing) as attempt:
            self.assertFalse(run.push(lp))
        attempt.assert_called_once()
        self.assertIn("taken by another run", lp.state["merge_note"])
        self.assertEqual(self.on_origin(), run.git(self.owner, "rev-parse", "HEAD"))

    def test_a_failed_or_stopped_read_never_means_absent(self):
        lp = self.stale_branch()
        with patch.object(deliver, "git_push") as push:
            with patch.object(deliver, "remote_tip", return_value=(128, None, "")):
                self.assertFalse(run.push(lp))
                self.assertTrue(lp.state["merge_failed"])
                self.assertIn("cannot read", lp.state["merge_note"])
            with patch.object(deliver, "remote_tip", side_effect=gitcall.Stopped("stopped")):
                with self.assertRaises(gitcall.Stopped):
                    run.push(lp)
        push.assert_not_called()
        self.assertFalse(lp.state.get("pushed"))

    def stopped_push(self, push, destination="origin"):
        lp, run_dir, _ = make_loop(self.root, self.wt)
        del lp.state["delivery_sha"]            # the fixture's; this run has pushed nothing yet
        real = run.git_out

        def stopped_after(cwd, *args, **kw):
            answer = real(cwd, *args, **kw)
            if args[0] == "push":
                raise run.Stopped("killed after origin took the push")
            return answer

        with patch.object(gitcall, "git_out", side_effect=stopped_after), \
                self.assertRaises(run.Stopped):
            push(lp)
        pushed = self.on_origin(destination)
        # the retry reads the run back and rebases onto a target that moved meanwhile
        (self.owner / "moved.txt").write_text("moved\n")
        run.git(self.owner, "add", ".")
        run.git(self.owner, "commit", "-m", "main moved")
        run.git(self.owner, "push", "origin", "main")
        lp.state = record.read_state(run_dir)

        def checks(cmds, wt, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            return True, "$ true\n[exit 0]\n"

        self.enterContext(patch.object(gate, "run_done_when", side_effect=checks))
        return lp, pushed

    def test_a_push_origin_took_before_it_stopped_stays_ours(self):
        lp, pushed = self.stopped_push(lambda lp: landing(lp, lambda: run.push(lp)))
        self.assertFalse(landing(lp, lambda: run.push(lp)))
        self.assertTrue(landing(lp, lambda: run.push(lp)))
        self.assertNotEqual(run.git(self.wt, "rev-parse", "HEAD"), pushed)
        self.assertEqual(self.on_origin(), run.git(self.wt, "rev-parse", "HEAD"))

    def test_direct_push_after_a_lost_answer_without_a_tracking_ref(self):
        run.git(self.wt, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
        with patch.object(deliver, "remote_tip", side_effect=AssertionError("first push needs no read")):
            lp, pushed = self.stopped_push(run.push)
        self.assertTrue(roundloop.integrate(lp, "origin/main"))
        self.assertNotEqual(run.git(self.wt, "rev-parse", "HEAD"), pushed)
        self.assertFalse(run.git(self.wt, "rev-parse", "--verify", "--quiet",
                                 "refs/remotes/origin/ak/test", check=False))
        with patch.object(deliver, "git_push", wraps=deliver.git_push) as push:
            self.assertTrue(run.push(lp), lp.state.get("merge_note"))
        self.assertIn(f"--force-with-lease=ak/test:{pushed}", push.call_args.args)
        self.assertEqual(self.on_origin(), run.git(self.wt, "rev-parse", "HEAD"))

    def on_origin(self, destination="origin"):
        return run.git(self.owner, "ls-remote", destination, "refs/heads/ak/test").split()[0]

    def take(self):
        """Another run pushes the same name with work of its own."""
        run.git(self.owner, "checkout", "-b", "ak/test")
        (self.owner / "other.txt").write_text("other\n")
        run.git(self.owner, "add", ".")
        run.git(self.owner, "commit", "-m", "other run")
        run.git(self.owner, "push", "origin", "ak/test")

    def refused(self, lp):
        self.assertFalse(landing(lp, lambda: run.push(lp)))
        self.assertIn("taken by another run", lp.state["merge_note"])
        self.assertEqual(self.on_origin(), run.git(self.owner, "rev-parse", "HEAD"))

    def test_a_name_taken_before_integration_is_refused(self):
        # the fetch adopts the other run's commit as the tracking ref, so a lease on that
        # ref alone would let this push replace it
        lp, _, _ = make_loop(self.root, self.wt)
        self.take()
        self.refused(lp)

    def test_a_name_taken_during_the_push_is_refused(self):
        lp, _, _ = make_loop(self.root, self.wt)
        real = run.git_out

        def racing(cwd, *args, **kw):
            if args[0] == "push":
                # another run pushes the name, and a fetch in another worktree records it
                self.take()
                real(cwd, "fetch", "origin")
            return real(cwd, *args, **kw)

        with patch.object(gitcall, "git_out", side_effect=racing):
            self.refused(lp)

if __name__ == "__main__":
    unittest.main()
