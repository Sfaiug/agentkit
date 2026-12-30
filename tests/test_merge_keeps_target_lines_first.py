"""A branch merged onto its target keeps the target's lines first, as a rebase would.

A union-merged file (ATLAS's `migrations/ORDER`) reads the target's new lines before the
branch's, whether the run integrates by merge or the lander stacks it, and a merge that
conflicts still stops in progress for the conflict handling.  Offline: throwaway repos.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import errno
import fcntl
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_step as fixture
from agentkit import config, deliver, gitcall, land, roundloop, run, transitions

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
        tip = self.advance(**{"work.txt": "conflict"})
        wt, head = self.wt, self.lp.state["delivery_sha"]

        def log(line):
            if "conflict round" in line:
                subprocess.check_call(["git", "-C", wt, "rebase", "--abort"])

        with patch.object(self.lp, "log", log), patch.object(roundloop, "execute") as fixer:
            self.assertRaises(config.Error, roundloop.integrate, self.lp, "origin/main")
            fixer.assert_not_called()

        def interrupted(*args):
            subprocess.check_call(["git", "-C", wt, "rebase", "--abort"])
            self.assertEqual(subprocess.call(["git", "-C", wt, "rebase", tip]), 1)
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

    def test_tags_cannot_override_the_target_in_final_check_integrate_or_land(self):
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

    def _land_after_rewrite(self, tip, onto):
        lp, wt, upstream = self.lp, self.wt, "origin/main"
        lp.state.update(verdict=None, review=None,
                        review_pending={"round": 1, "summary": "work", "record": False})
        run.git(wt, "fetch", "--refmap=", "--no-write-fetch-head", "origin", "refs/heads/main")
        answers = iter(["VERDICT: FAIL\n\n## Findings\n- work.txt:1 - fix the work\n",
                        "VERDICT: PASS\n\n## Findings\n- none\n"])

        def review(cfg, name, body, workspace, out, role, session, log, limit=None, **_kw):
            return 0, next(answers), session, False

        def fix(*args, **_kw):
            self.assertEqual(run.git(wt, "rev-parse", "HEAD^"), tip)
            run.git(wt, "rebase", "--onto", onto, "HEAD^")
            (wt / "work.txt").write_text("fixed\n")
            return "Rebuilt the work commit."

        def verify():
            return roundloop.integrate(lp, upstream, tip=tip) and roundloop.final_check(lp, upstream)

        sent = []
        with patch.object(roundloop.turns, "call_retrying", side_effect=fixture.submitting(review)), \
                patch.object(roundloop, "execute", side_effect=fix):
            ok = deliver.land(lp, upstream, verify, lambda: sent.append(True) or True)
        self.assertTrue(roundloop.current_review(lp))
        return ok, sent

    def test_landing_fixer_cannot_drop_the_pinned_target_for_a_stale_tracking_ref(self):
        tip = self.advance(fresh="present")
        self.assertEqual(self._land_after_rewrite(tip, "origin/main"), (False, []))
        self.assertTrue(self.lp.state["merge_failed"])
        self.assertIn(tip[:12], self.lp.state["merge_note"])
        self.assertFalse(self.lp.state.get("on_target"))

    def test_landing_fixer_can_keep_the_pinned_target(self):
        tip = self.advance(fresh="present")
        self.assertEqual(self._land_after_rewrite(tip, tip), (True, [True]))
        self.assertEqual((self.wt / "fresh").read_text(), "present")

    def test_direct_integration_leaves_shared_refs_alone_in_a_dev_only_checkout(self):
        wt, owner, base = self.wt, self.owner, self.lp.base_sha
        run.git(owner, "push", "origin", "main:dev")
        run.git(wt, "config", "remote.origin.fetch", "+refs/heads/dev:refs/remotes/origin/dev")
        run.git(wt, "fetch", "origin")
        run.git(wt, "branch", "other", base)
        run.git(wt, "branch", "backup", "HEAD")
        run.git(wt, "symbolic-ref", "refs/remotes/origin/main", "refs/heads/other")
        run.git(wt, "tag", "origin/main", base)
        run.git(wt, "config", "fetch.prune", "true")
        run.git(wt, "config", "fetch.pruneTags", "true")
        run.git(wt, "config", "rebase.updateRefs", "true")

        def shared():
            return ((wt / ".git/FETCH_HEAD").read_bytes(),
                    run.git(wt, "for-each-ref", "--format=%(refname) %(symref) %(objectname)",
                            "refs/remotes", "refs/tags", "refs/heads/other", "refs/heads/backup"))

        before = shared()
        tip = self.advance(fresh="present")
        run.git(owner, "push", "origin", "main:dev", "main:refs/tags/server")
        self.assertTrue(roundloop.integrate(self.lp, "origin/main"))
        self.assertEqual((self.lp.base_sha, self.lp.state["target_sha"], run.git(wt, "rev-parse", "HEAD^")),
                         (tip, tip, tip))
        self.assertEqual(shared(), before)

    def test_failed_fetch_rechecks_the_exact_branch_for_deletion(self):
        origin, fetch = self.root / "origin.git", gitcall.fetch
        run.git(origin, "branch", "release")
        run.git(origin, "tag", "release")

        def delete(*args, **kwargs):
            run.git(origin, "branch", "-D", "release")
            run.git(origin, "branch", "release/next")
            run.git(origin, "branch", "other/refs/heads/release")
            result = fetch(*args, **kwargs)
            self.assertNotEqual(result[0], 0)
            return result

        with patch.object(gitcall, "fetch", delete):
            self.assertFalse(roundloop.integrate(self.lp, "origin/release"))
        self.assertTrue(self.lp.state["merge_failed"])
        self.assertEqual(self.lp.state["merge_note"],
                         "origin/release does not exist on origin; nothing to merge into")

    def test_a_successful_fetch_cannot_switch_the_advertised_tip(self):
        fetch, before = gitcall.fetch, run.git(self.wt, "rev-parse", "HEAD")

        def move(*args, **kwargs):
            self.advance()
            return fetch(*args, **kwargs)

        with patch.object(gitcall, "fetch", move):
            self.assertFalse(roundloop.integrate(self.lp, "origin/main"))
        self.assertTrue(self.lp.state["merge_failed"])
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), before)
        self.assertNotIn("target_sha", self.lp.state)

    def test_a_shallow_answer_needs_the_local_parents_and_can_borrow_them(self):
        self.advance()
        tip = self.advance(fresh="present")
        proxy = self.root / "proxy.git"
        run.git(self.root, "clone", "--bare", "--depth=1", (self.root / "origin.git").as_uri(), str(proxy))
        run.git(self.wt, "remote", "set-url", "origin", str(proxy))
        self.assertFalse(roundloop.integrate(self.lp, "origin/main"))
        self.assertTrue(self.lp.state["merge_failed"])
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), self.lp.state["delivery_sha"])
        self.assertNotIn("target_sha", self.lp.state)
        with patch.dict(os.environ, GIT_ALTERNATE_OBJECT_DIRECTORIES=str(self.owner / ".git/objects")):
            self.assertTrue(roundloop.integrate(self.lp, "origin/main"))
            self.assertEqual(self.lp.base_sha, tip)

    def test_only_history_already_in_head_can_stop_at_a_shallow_boundary(self):
        tip = self.advance()
        run.git(self.wt, "fetch", "origin")
        shallow = self.wt / ".git/shallow"
        shallow.write_text(tip + "\n")
        self.assertFalse(roundloop.integrate(self.lp, "origin/main"))
        self.assertTrue(self.lp.state["merge_failed"])
        shallow.write_text(self.lp.base_sha + "\n")
        self.assertTrue(roundloop.integrate(self.lp, "origin/main"))
        self.assertEqual(self.lp.base_sha, tip)

    def test_stopped_object_check_hides_even_part_of_an_inline_setting(self):
        real = gitcall.run_capped

        def stop(cmd, **kwargs):
            if cmd[3:4] == ["cat-file"]:
                return subprocess.CompletedProcess(cmd, 1, "acme-left", "acme-right: terminal prompts disabled")
            return real(cmd, **kwargs)

        with patch.dict(os.environ, GIT_CONFIG_PARAMETERS="'acme.profile=acme-left-acme-right'"), \
                patch.object(gitcall, "run_capped", stop), self.assertRaises(gitcall.Stopped) as error:
            roundloop.integrate(self.lp, "origin/main")
        self.assertNotIn("acme-left", str(error.exception))
        self.assertNotIn("acme-right", str(error.exception))
        self.assertFalse(self.lp.state["merge_failed"])

    def test_onbranch_pack_refs_race_fails_cleanly_while_stops_propagate(self):
        inc = self.root / "branch.cfg"
        run.git(self.wt, "config", "--file", str(inc), "remote.origin.url", str(self.root / "origin.git"))
        run.git(self.wt, "config", "--unset", "remote.origin.url")
        run.git(self.wt, "config", "includeIf.onbranch:ak/test.path", str(inc))
        fetch, op, fetched = gitcall.fetch, open, []

        def remember(*args, **kwargs):
            result = fetch(*args, **kwargs)
            fetched.append(result[0])
            return result

        def pack(path, *args, **kwargs):
            if fetched and path == self.wt / ".git/refs/heads/ak/test" and path.exists():
                subprocess.run(["git", "-C", str(self.wt), "pack-refs", "--all"], check=True)
            return op(path, *args, **kwargs)

        with patch.object(gitcall, "fetch", remember), patch("builtins.open", pack):
            self.assertFalse(roundloop.integrate(self.lp, "origin/main"))
        self.assertTrue(self.lp.state["merge_failed"])
        self.assertNotIn("target_sha", self.lp.state)
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), self.lp.state["delivery_sha"])
        self.lp.state["merge_failed"] = False
        with patch.object(gitcall, "git_dir", side_effect=gitcall.Stopped("bad acme-askpass-private.cfg")), \
                self.assertRaises(gitcall.Stopped) as stopped:
            roundloop.integrate(self.lp, "origin/main")
        self.assertNotIn("acme-askpass-private.cfg", str(stopped.exception))
        self.assertIsNone(stopped.exception.__cause__)
        self.assertFalse(self.lp.state["merge_failed"])

        # Older Git's reftable stat fallback normalizes filesystem errors cleanly too.
        real_stat, real_capped = os.stat, gitcall.run_capped

        def older_git(cmd, *args, **kwargs):
            if "--show-ref-format" in cmd:
                return subprocess.CompletedProcess(cmd, 0, "--show-ref-format\n", "")
            return real_capped(cmd, *args, **kwargs)

        def fail_reftable(path, *args, **kwargs):
            if path == self.wt / ".git/reftable":
                raise OSError(errno.EIO, "I/O error", str(path))
            return real_stat(path, *args, **kwargs)

        with patch.object(gitcall, "run_capped", older_git), patch.object(os, "stat", fail_reftable):
            self.assertFalse(roundloop.integrate(self.lp, "origin/main"))
        self.assertTrue(self.lp.state["merge_failed"])

    def test_onbranch_deliver_land_handles_pack_refs_and_unreadable_config_after_fetch(self):
        inc = self.root / "acme-settings.cfg"
        run.git(self.wt, "config", "--file", str(inc), "remote.origin.url", str(self.root / "origin.git"))
        run.git(self.wt, "config", "--unset", "remote.origin.url")
        run.git(self.wt, "config", "includeIf.onbranch:ak/test.path", str(inc))
        op, verified, actions = open, [], []

        def verify():
            ok = roundloop.integrate(self.lp, "origin/main")
            verified.append(ok)
            return ok

        def pack(path, *args, **kwargs):
            if verified and path == self.wt / ".git/refs/heads/ak/test" and path.exists():
                actions.append("pack")
                subprocess.run(["git", "-C", str(self.wt), "pack-refs", "--all"], check=True)
            return op(path, *args, **kwargs)

        with patch("builtins.open", pack):
            ok = deliver.land(self.lp, "origin/main", verify, lambda: actions.append("deliver") or True)
        self.assertTrue(ok)
        self.assertEqual(actions, ["pack", "deliver"])

        # A broken onbranch config written right after fetch preserves the safe merge_failed note on exit.
        real = gitcall.fetch

        def partial(*args, **kwargs):
            result = real(*args, **kwargs)
            inc.write_text("[remote\n")
            return result

        with patch.object(gitcall, "fetch", partial):
            ok = deliver.land(self.lp, "origin/main", lambda: roundloop.integrate(self.lp, "origin/main"),
                              self.fail)
        self.assertFalse(ok)
        self.assertTrue(self.lp.state["merge_failed"])
        self.assertNotIn(inc.name, self.lp.state["merge_note"])

    def test_stopped_direct_integration_hides_config_paths_across_fetch_and_checks(self):
        tip = self.advance(extra="new")
        cfg = self.root / "acme-askpass-private.cfg"
        real, seen = gitcall.run_capped, []
        inline = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "include.path", "GIT_CONFIG_VALUE_0": str(cfg)}
        glob = {"GIT_CONFIG_GLOBAL": str(cfg)}
        cases = (
            ("ls-remote", glob, None), ("fetch", glob, None), ("rev-parse", glob, None),
            ("cat-file", inline, None), ("--quiet", inline, None),
            ("--merges", glob, None), ("--no-walk=unsorted", glob, None),
            ("--is-ancestor", glob, None), (f"{tip}^{{commit}}", glob, tip),
        )
        for phase, env, supplied in cases:
            cfg.write_text("")

            def race(cmd, *args, _p=phase, **kwargs):
                if ((_p in ("ls-remote", "fetch") and cmd[3:4] == [_p])
                        or (cmd[3:4] == [_p] and any(a.startswith(tip) for a in cmd[4:]))
                        or ("rev-list" in cmd and _p in cmd and tip in cmd)
                        or (_p in ("--merges", "--no-walk=unsorted", "--is-ancestor", f"{tip}^{{commit}}")
                            and _p in cmd[3:])):
                    seen.append(_p)
                    cfg.write_text("[remote\n")
                    try:
                        return real(cmd, *args, **kwargs)
                    finally:
                        cfg.write_text("")
                return real(cmd, *args, **kwargs)

            with self.subTest(phase=phase), patch.dict(os.environ, env), \
                    patch.object(gitcall, "run_capped", race), self.assertRaises(gitcall.Stopped) as err:
                roundloop.integrate(self.lp, "origin/main", tip=supplied)
            self.assertNotIn(cfg.name, str(err.exception))
            self.assertFalse(self.lp.state["merge_failed"])
        self.assertEqual(seen, [p for p, _, _ in cases])
        run.git(self.wt, "config", "remote.origin.uploadpack", "acme-local-uploader")
        with self.assertRaisesRegex(config.Error, "acme-local-uploader"):
            gitcall.fetch(self.wt, "origin", check=True)

    def test_direct_land_checks_main_without_fetching_in_a_dev_only_checkout(self):
        base = self.lp.base_sha
        run.git(self.owner, "push", "origin", "HEAD:refs/heads/dev")
        run.git(self.wt, "config", "remote.origin.fetch", "+refs/heads/dev:refs/remotes/origin/dev")
        run.git(self.wt, "fetch", ".", "HEAD")
        note = self.wt / ".git/FETCH_HEAD"
        before = note.read_bytes(), run.git(self.wt, "show-ref")

        self.assertTrue(deliver.land(self.lp, "origin/main", lambda: True, lambda: True))
        self.assertFalse(deliver.land(self.lp, "origin/main", lambda: self.advance() != base, self.fail))
        self.assertEqual(self.lp.state["waiting_on"], {"ref": "origin/main", "sha": base})
        self.assertEqual((note.read_bytes(), run.git(self.wt, "show-ref")), before)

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

    def _fresh_case(self, name):
        root = self.root / name
        _, owner, wt = fixture.make_repos(root)
        return root, owner, wt, fixture.make_loop(root, wt)[0]

    def _raw_top(self, cwd):
        return subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=cwd, text=True).strip()

    def _assert_locked(self, path):
        with path.open("a") as probe, self.assertRaises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True

    @contextmanager
    def _on_lock_wait(self, lp, lock_path, act):
        with lock_path.open("a") as busy:
            fcntl.flock(busy, fcntl.LOCK_EX)
            write = lp.write
            def hooked():
                write()
                if lp.state.get("delivery_wait"):
                    act()
                    fcntl.flock(busy, fcntl.LOCK_UN)
            with patch.object(lp, "write", hooked):
                yield

    def test_direct_land_rejects_checkout_and_remote_switches_during_verify_wait_and_read(self):
        # Independent evidence for checkout moves during verify and symlink switches during lock wait.
        other, active, sent = self.root / "other", self.root / "active", []
        run.git(self.root, "clone", str(self.owner), str(other))
        active.symlink_to(self.wt)
        self.lp.wt = active
        self.lp.state.update(worktree=str(active), repo=str(active))
        def move_during_verify():
            archived = self.wt.rename(self.root / "archived")
            active.unlink()
            active.symlink_to(archived)
            other.rename(self.wt)
            return True
        with self.assertRaises(config.Error):
            deliver.land(self.lp, "origin/main", move_during_verify, lambda: sent.append(True) or True)
        self.assertEqual((sent, (self.wt / ".git/FETCH_HEAD").exists()), ([], False))
        wait_root, owner, wt, lp = self._fresh_case("wait-switch")
        sibling, lp.wt = wait_root / "other", wait_root / "active"
        run.git(wait_root, "clone", str(owner), str(sibling))
        lp.wt.symlink_to(wt)
        lp.state.update(worktree=str(lp.wt))
        wanted = deliver.turn_path(lp, "origin/main")
        self.assertNotEqual(wanted, deliver.merge_lock_path(str(owner), "origin/main"))
        def switch_link():
            link = wait_root / "next"
            link.symlink_to(sibling)
            link.replace(lp.wt)
        with self._on_lock_wait(lp, wanted, switch_link), self.assertRaises(config.Error):
            deliver.land(lp, "origin/main", lambda: run.git(lp.wt, "rev-parse", "--show-toplevel") == str(wt),
                         lambda: sent.append("switched") or True)
        self.assertEqual((sent, (sibling / ".git/FETCH_HEAD").exists()), ([], False))
        # A lost linked checkout inside a containing repo must not fall back to the outer repo.
        nest_root, _, outer, _ = self._fresh_case("nested-loss")
        inner, outer_fetch = outer / "run", outer / ".git/FETCH_HEAD"
        run.git(outer, "worktree", "add", "--detach", str(inner), "HEAD")
        lp = fixture.make_loop(nest_root, inner)[0]
        outer_fetch.unlink(missing_ok=True)
        with self._on_lock_wait(lp, deliver.turn_path(lp, "origin/main"),
                                lambda: (inner / ".git").rename(nest_root / "moved")), \
                patch.dict(os.environ, GIT_DIR=str(inner / ".git"), GIT_WORK_TREE=str(inner)), \
                self.assertRaises(config.Error):
            deliver.land(lp, "origin/main", lambda: roundloop.final_check(lp, "origin/main"),
                         lambda: sent.append("lost") or True)
        self.assertEqual((sent, outer_fetch.exists()), ([], False))

        def after_read(act):
            read = transitions.origin_branch_sha
            def hooked(*args, **kw):
                tip = read(*args, **kw)
                act()
                return tip
            return patch.object(transitions, "origin_branch_sha", hooked)

        # Remote URL switched during verify, during the lock wait, or right after reading origin.
        for phase in ("verify", "wait", "after"):
            with self.subTest(phase=phase):
                phase_root, phase_owner, phase_wt, lp = self._fresh_case(f"remote-{phase}")
                different = phase_root / "different.git"
                run.git(phase_root, "clone", "--bare", str(phase_owner), str(different))
                start = deliver.turn_path(lp, "origin/main")
                change = lambda: subprocess.run(["git", "remote", "set-url", "origin", str(different)],
                                                cwd=phase_wt, check=True)
                with ExitStack() as stack:
                    if phase == "wait":
                        stack.enter_context(self._on_lock_wait(lp, start, change))
                    if phase == "after":
                        stack.enter_context(after_read(change))
                    with self.assertRaises(config.Error):
                        deliver.land(lp, "origin/main", lambda: (change() if phase == "verify" else None) or True,
                                     lambda: sent.append(phase) or True)
                self.assertEqual((sent, deliver.turn_path(lp, "origin/main") != start), ([], True))
        # Replaced lock inode during wait is reacquired; replacement during the read aborts; EIO fails fast.
        for when in ("wait", "read"):
            with self.subTest(lock_replaced=when):
                _, _, _, lp = self._fresh_case(f"lock-replaced-{when}")
                lock_path = deliver.turn_path(lp, "origin/main")
                replace = lambda: (lock_path.unlink(), lock_path.touch())
                if when == "wait":
                    with self._on_lock_wait(lp, lock_path, replace):
                        self.assertTrue(deliver.land(lp, "origin/main", lambda: True,
                                                     lambda: self._assert_locked(deliver.turn_path(lp, "origin/main"))))
                else:
                    with after_read(replace), self.assertRaises(config.Error):
                        deliver.land(lp, "origin/main", lambda: True, lambda: sent.append("read") or True)
                    self.assertEqual(sent, [])
        _, _, _, lp = self._fresh_case("lock-eio")
        eio_path, real_stat, reads = deliver.turn_path(lp, "origin/main"), os.stat, [0]
        def fail_stat(path, *a, **kw):
            if path == eio_path:
                reads[0] += 1
                raise OSError(errno.EIO, "I/O error", str(path))
            return real_stat(path, *a, **kw)
        with patch.object(os, "stat", fail_stat), self.assertRaises(OSError):
            deliver.land(lp, "origin/main", lambda: True, self.fail)
        self.assertEqual(reads[0], 1)
        # Rebinding lp.wt or changing cwd with a relative lp.wt during verify cannot fetch or submit a sibling.
        start_cwd = Path.cwd()
        for mode in ("scratch", "relative"):
            with self.subTest(rebind=mode):
                rebind_root, _, rebind_wt, lp = self._fresh_case(f"rebind-{mode}")
                sib = rebind_root / "build" / "wt"
                run.git(rebind_wt, "worktree", "add", "--detach", str(sib), lp.base_sha)
                sib_fetch = Path(run.git(sib, "rev-parse", "--absolute-git-dir")) / "FETCH_HEAD"
                try:
                    if mode == "relative":
                        os.chdir(rebind_root)
                        lp.wt = Path("wt")
                    with self.assertRaises(config.Error):
                        deliver.land(lp, "origin/main",
                                     lambda: (os.chdir("build") if mode == "relative" else setattr(lp, "wt", sib)) or True,
                                     lambda: sent.append(mode) or True)
                finally:
                    os.chdir(start_cwd)
                self.assertEqual((sent, sib_fetch.exists()), ([], False))

    def test_direct_land_scopes_locks_raw_git_overlapping_threads_and_rejects_stale_root(self):
        expected, sibling, sub = deliver.turn_path(self.lp, "origin/main"), self.root / "other", self.wt / "src"
        run.git(self.root, "clone", str(self.owner), str(sibling))
        sub.mkdir()
        # Sibling GIT_DIR/GIT_WORK_TREE cannot divert the destination lock or raw Git in verify/submit.
        observed = []
        for cwd, pins in ((self.wt, {"GIT_DIR": str(sibling / ".git"), "GIT_WORK_TREE": str(sibling)}),
                          (sub, {"GIT_WORK_TREE": "."})):
            observe = lambda phase: observed.append((phase, run.git(cwd, "rev-parse", "--show-toplevel"),
                                                     self._raw_top(cwd))) or True
            with patch.dict(os.environ, pins):
                before = dict(os.environ)
                if cwd == self.wt:
                    self.assertNotEqual(deliver.turn_path(self.lp, "origin/main"), expected)
                self.assertTrue(deliver.land(self.lp, "origin/main", lambda: observe("verify"),
                                             lambda: self._assert_locked(expected) and observe("submit")))
                self.assertEqual(dict(os.environ), before)
        self.assertEqual(observed, [(phase, str(self.wt), str(self.wt)) for phase in ("verify", "submit")] * 2)
        # Valid GIT_WORK_TREE pin works for run.git + raw Git; linked worktree integrates under main pin.
        tip, sent = self.advance(fresh="update"), []
        with patch.dict(os.environ, GIT_WORK_TREE=str(self.wt)):
            before = dict(os.environ)
            self.assertTrue(deliver.land(
                self.lp, "origin/main",
                lambda: roundloop.integrate(self.lp, "origin/main") and roundloop.final_check(self.lp, "origin/main"),
                lambda: sent.append((run.git(self.wt, "rev-parse", "--show-toplevel"), self._raw_top(self.wt))) or True))
            self.assertEqual((dict(os.environ), gitcall.tool_env()["GIT_WORK_TREE"]), (before, before["GIT_WORK_TREE"]))
        self.assertEqual((sent, run.git(self.wt, "rev-parse", "HEAD^"), (sibling / "fresh").exists()),
                         ([(str(self.wt), str(self.wt))], tip, False))
        # Overlapping deliveries keep GIT_NO_REPLACE_OBJECTS continuously set and restore caller env on last exit.
        other_wt = self.root / "second"
        run.git(self.wt, "fetch", "origin")
        run.git(self.wt, "worktree", "add", "--detach", str(other_wt), "HEAD")
        other_lp = fixture.make_loop(self.root / "second-run", other_wt)[0]
        run.git(self.wt, "replace", "HEAD", "HEAD^")
        first_in, second_in, first_out, overlap, popped, real_pop = Event(), Event(), Event(), [], [], os.environ.pop
        reloaded = {"GIT_DIR": str(self.owner / ".git"), "GIT_WORK_TREE": str(self.owner)}
        with patch.dict(os.environ, **reloaded, GIT_NO_REPLACE_OBJECTS="1"):
            before = dict(os.environ)
            with ThreadPoolExecutor(2) as pool, \
                    patch.object(os.environ, "pop", lambda key, *a: (popped.append(key), real_pop(key, *a))[1]):
                first = pool.submit(deliver.land, self.lp, "origin/main",
                                    lambda: (first_in.set(), second_in.wait(5)) and True,
                                    lambda: overlap.append(subprocess.check_output(
                                        ["git", "ls-tree", "--name-only", "HEAD", "work.txt"],
                                        cwd=self.wt, text=True).strip()) or True)
                self.assertTrue(first_in.wait(5))
                os.environ.update(reloaded)
                second = pool.submit(deliver.land, other_lp, "origin/main", lambda: (second_in.set(), first_out.wait(5))[-1],
                                     lambda: overlap.append((run.git(other_wt, "rev-parse", "--show-toplevel"), self._raw_top(other_wt))) or True)
                try:
                    self.assertTrue(first.result())
                finally:
                    first_out.set()
                self.assertTrue(second.result())
            self.assertEqual((overlap, dict(os.environ), "GIT_NO_REPLACE_OBJECTS" in popped),
                             (["work.txt", (str(other_wt), str(other_wt))], before, False))
        run.git(self.wt, "replace", "-d", "HEAD")
        old, linked = run.git(self.wt, "rev-parse", "HEAD"), self.root / "linked"
        run.git(self.wt, "branch", "-m", "other")
        run.git(self.wt, "worktree", "add", "-b", "ak/test", str(linked), old)
        lp, tip2, delivered = fixture.make_loop(self.root, linked)[0], self.advance(**{"new.txt": "update"}), []
        with patch.dict(os.environ, GIT_DIR=str(self.wt / ".git"), GIT_WORK_TREE=str(self.wt)):
            before = dict(os.environ)
            self.assertTrue(deliver.land(
                lp, "origin/main", lambda: roundloop.integrate(lp, "origin/main") and roundloop.final_check(lp, "origin/main"),
                lambda: delivered.append(run.git(linked, "rev-parse", "--show-toplevel")) or True))
            self.assertEqual((dict(os.environ), gitcall.tool_env()["GIT_DIR"]), (before, before["GIT_DIR"]))
        self.assertEqual((delivered, run.git(self.wt, "rev-parse", "HEAD"), run.git(linked, "rev-parse", "HEAD^")),
                         ([str(linked)], old, tip2))
        # Stale core.worktree must be refused before any work even under an apparent caller pin.
        run.git(self.wt, "config", "core.worktree", str(sibling))
        with patch.dict(os.environ, GIT_WORK_TREE="."):
            before = dict(os.environ)
            self.assertEqual(run.git(self.wt, "rev-parse", "--show-toplevel"), str(self.wt))
            with self.assertRaisesRegex(config.Error, "core.worktree"):
                deliver.land(self.lp, "origin/main", self.fail, self.fail)
            self.assertEqual((dict(os.environ), gitcall.tool_env()["GIT_WORK_TREE"], gitcall.integration.get()),
                             (before, ".", None))


if __name__ == "__main__":
    unittest.main()
