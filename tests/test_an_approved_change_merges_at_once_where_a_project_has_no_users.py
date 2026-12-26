"""Approval on a target without users delivers now, even after a conflict or an interruption."""

import fcntl
import json
import unittest
from unittest.mock import Mock, patch

import test_key_every_change_lands_through_the_whole_suite as whole
import test_lander as lander
import test_merge_step as step
from agentkit import behind, config, deliver, gitcall, land, record, roundloop, run

RULES = whole.RULES.replace("health:", "users: none\nhealth:")


class Approved(unittest.TestCase):
    line = whole.EveryChangeLandsThroughTheWholeSuite.line
    start = whole.EveryChangeLandsThroughTheWholeSuite.start

    def test_chosen_tests_then_merge_then_whole_suite(self):
        line = self.line(**{"AGENTS.md": RULES})
        runs = line.home.path / ".agentkit/runs"
        runs.mkdir(exist_ok=True)
        turn = runs / deliver.merge_lock_path(str(line.rig.bare), "origin/main").name
        with turn.with_suffix(".lander.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            directory = self.start(line, whole.PROSE)
            state = json.loads((directory / "run.json").read_text())
            self.assertTrue(state["merged"], state)
            self.assertEqual(state["final_check"]["where"], "behind")
            self.assertIn(("alone", ""), line.runs())
            self.assertEqual(line.whole(), 0)
            tree = line.rig.origin("rev-parse", "main^{tree}")
            message = line.rig.origin("log", "-1", "--format=%b", "main")
            self.assertTrue(message.endswith(f"\n\nSuite-Follows-Tree: {tree}"), message)
            owed, = json.loads(turn.with_suffix(".behind").read_text())
            self.assertEqual((owed["run"], owed["commit"]), (directory.name, line.rig.head()))
        line.rig.git("config", "remote.origin.fetch", "+refs/heads/ak/*:refs/remotes/origin/ak/*")
        line.rig.git("update-ref", "refs/remotes/origin/main", line.base)
        done = line.home.ak("run", "--lander", turn.name, timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(line.whole(), 1)
        self.assertIn(tree, json.loads(turn.with_suffix(".green").read_text())["trees"])
        self.assertFalse(turn.with_suffix(".behind").exists())


class Join(unittest.TestCase):
    setUp = step.MergeStep.setUp
    review_call = step.MergeStep.review_call

    def passed(self, users="none", kit="", once="true", **files):
        _, self.owner, wt = step.make_repos(self.root)
        (self.owner / "AGENTS.md").write_text(f"---\nusers: {users}\ntests: true\n---\n")
        (self.owner / "release.py").write_text(kit)
        self.advance()
        run.git(wt, "fetch", "origin")
        run.git(wt, "rebase", "origin/main")
        for path, text in files.items():
            (wt / path).write_text(text)
        if files:
            run.git(wt, "add", ".")
            run.git(wt, "commit", "-m", "change")
        lp, directory, _ = step.make_loop(self.root, wt)
        (directory / "task.md").write_text(
            f"# Work\n\n## Done when\n```bash\ntest -f work.txt\n{once}  # once\n```\n")
        return lp

    def advance(self):
        run.git(self.owner, "add", ".")
        run.git(self.owner, "commit", "-m", "target")
        run.git(self.owner, "push", "origin", "main")

    def parked(self, lp):
        self.assertFalse(deliver.join_line(lp, lp.upstream, lambda: self.fail("delivered")))
        self.assertEqual(lp.state["state"], "waiting")
        self.assertTrue(land.unchecked(lp.state["waiting_on"]))

    def test_own_once_still_needs_the_line(self):
        self.parked(self.passed(once="test -f work.txt"))

    def test_a_branch_cannot_switch_off_real_users(self):
        self.parked(self.passed(users="real", **{"AGENTS.md": RULES}))

    def test_upgrading_an_old_kit_goes_through_the_line(self):
        self.parked(self.passed(kit="Suite-Passed-Tree", **{"release.py": "Suite-Follows-Tree"}))

    def test_a_repair_naming_the_suite_lands_on_a_target_with_the_new_kit(self):
        lp = self.passed(kit="Suite-Passed-Tree\nSuite-Follows-Tree")
        lp.state.update(repair={"command": "true"}, repair_tip=lp.base_sha)
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def test_a_merge_that_finishes_during_the_retry_still_owes_its_suite(self):
        lp = self.passed()
        merges = []

        def gh(cwd, *args, **_kw):
            if args[:2] == ("pr", "merge"):
                merges.append(args)
                return 1, step.IN_PROGRESS
            if "graphql" in args:
                return 0, json.dumps("Work")
            # GitHub read the PR as open, then finished merging before git read main.
            run.git(self.owner, "fetch", "origin")
            run.git(self.owner, "merge", "--squash", "origin/ak/test")
            self.advance()
            return 0, step.on_github(self.root / "origin.git")

        def merge():
            return deliver.push(lp) and deliver.do_merge(lp, step.URL, lp.upstream)

        with patch.object(gitcall, "gh", side_effect=gh), patch.object(deliver.time, "sleep"):
            deliver.join_line(lp, lp.upstream, merge)
        self.assertEqual(len(merges), 1)
        self.assertTrue(lp.state["on_target"])
        owed = behind.owed(deliver.turn_path(lp, lp.upstream))
        self.assertEqual([(m["run"], m["commit"]) for m in owed],
                         [(lp.state["run_id"], run.git(self.owner, "rev-parse", "HEAD"))])

    def test_a_saved_delivery_resolves_a_new_conflict_outside_the_lock_then_delivers_once(self):
        lp = self.passed(shared="branch intent\n")
        # A narrow clone keeps origin/main at its old tip even after delivery fetched the new one.
        run.git(lp.wt, "config", "remote.origin.fetch", "+refs/heads/ak/*:refs/remotes/origin/ak/*")
        with patch.object(deliver, "merge_lock", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                deliver.join_line(lp, lp.upstream, lambda: self.fail("interrupted"))
        lp.state = record.read_state(lp.run_dir)
        wait = lp.state["waiting_on"]
        self.assertTrue(land.green_delivery(wait) and wait["behind"])
        self.assertEqual(lp.state["state"], "running")
        (self.owner / "shared").write_text("target intent\n")
        self.advance()

        def resolve(*args):
            with (config.RUNS / wait["line"]).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return step.resolve(lp.wt)

        merge = Mock(return_value=True)
        with patch.object(roundloop, "execute", side_effect=resolve) as fixer:
            self.assertTrue(deliver.join_line(lp, lp.upstream, merge))
        fixer.assert_called_once()
        merge.assert_called_once_with()
        self.assertTrue(roundloop.current_review(lp))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        self.assertNotIn("waiting_on", lp.state)


class Waiting(lander.LanderFixture, unittest.TestCase):
    def moves(self, users, **files):
        self.advance(**{"AGENTS.md": f"---\nusers: {users}\ntests: {lander.SUITE}\n---\n", **files})

    def goes(self, directory):
        wait = self.wait(directory)
        return land.green_delivery(wait) and wait.get("behind")

    def test_one_goes_at_once_as_soon_as_its_project_does(self):
        own, plain = self.member("fix-a"), self.member("fix-b", joined=2, once=lander.SUITE)
        # An ordinary fetch of this clone never moves origin/main.
        run.git(self.repo, "config", "remote.origin.fetch", "+refs/heads/ak/*:refs/remotes/origin/ak/*")
        self.enterContext(patch.object(land, "_check_members", return_value={}))
        for users, checkout in (("real", "ak/fix-b"), ("none", "main"), ("none", "ak/fix-b")):
            self.assertTrue(land.unchecked(self.wait(plain)))
            self.moves(users, **{"tip.txt": users + checkout})
            run.git(self.repo, "checkout", checkout)
            land.check_line(self.turn)
        self.assertTrue(land.unchecked(self.wait(own)))
        self.assertTrue(self.goes(plain))
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [plain.name])

    def test_one_in_another_clone_goes_too_and_one_without_its_checkout_holds_up_nobody(self):
        lost, plain = (self.member(name, joined, once=lander.SUITE)
                       for joined, name in enumerate(("fix-a", "fix-b"), 1))
        clone, gone = self.root / "clone", self.root / "gone"
        run.git(self.root, "clone", "--branch", "ak/fix-b", str(self.repo), str(clone))
        gone.mkdir()
        (gone / ".git").write_text("gitdir: ../acme/.git/worktrees/gone\n")
        for directory, places in ((lost, {"worktree": str(gone)}),
                                  (plain, {"repo": str(clone), "worktree": str(clone)})):
            with record.record(directory) as state:
                state.update(places)
        self.moves("none")
        land.check_line(self.turn)
        self.assertTrue(self.goes(plain))
        self.assertTrue(land.unchecked(self.wait(lost)))

    def test_a_tag_named_as_the_target_does_not_answer_for_it(self):
        plain = self.member(once=lander.SUITE)
        self.moves("none")
        run.git(self.repo, "tag", "origin/main")
        self.moves("real")
        run.git(self.repo, "checkout", "ak/fix-api")
        land.check_line(self.turn)
        self.assertEqual(len(self.checks), 1)
        self.assertNotIn("behind", self.wait(plain))

    def test_one_that_changes_as_the_pass_begins_waits_for_the_next(self):
        plain, own = self.member("fix-a", once=lander.SUITE), self.member("fix-b", joined=2)
        self.moves("none")
        run.git(self.repo, "checkout", "ak/fix-a")
        fetch = run.fetch

        def parks(*args, **kw):
            with record.record(plain) as state:
                state.update(pid=None, process_identity=None)
            return fetch(*args, **kw)

        with patch.object(run, "fetch", side_effect=parks):
            land.check_line(self.turn)
        self.assertTrue(land.unchecked(self.wait(plain)))
        self.assertTrue(land.green_delivery(self.wait(own)))
        land.check_line(self.turn)
        self.assertTrue(self.goes(plain))


if __name__ == "__main__":
    unittest.main()
