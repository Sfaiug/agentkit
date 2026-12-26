"""Approval on a target without users delivers now, even after a conflict or an interruption."""

import fcntl
import json
import unittest
from unittest.mock import Mock, patch

import test_key_every_change_lands_through_the_whole_suite as whole
import test_merge_step as step
from agentkit import behind, config, deliver, gate, gitcall, land, record, roundloop, run, turns

RULES = whole.RULES.replace("health:", "users: none\nhealth:")
CHECKS = gate.run_done_when     # before the fixture's stand-in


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

    def passed_by_the_line(self, users="none", once="test -f work.txt"):
        lp = self.passed(users=users, once=once)
        self.parked(lp)
        lp.state["waiting_on"]["land"] = run.git(lp.wt, "rev-parse", "HEAD^{tree}")
        (self.owner / "other").write_text("merged meanwhile\n")
        self.advance()
        return lp

    def test_a_change_the_line_passed_merges_though_others_merged_meanwhile(self):
        lp = self.passed_by_the_line("none")
        self.assertTrue(deliver.join_line(lp, lp.upstream,
                                          lambda: not deliver.owe_suite(lp.state, lp.wt)))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        owed, = behind.owed(deliver.turn_path(lp, lp.upstream))
        self.assertEqual(owed["run"], lp.state["run_id"])

    def test_its_own_once_red_on_the_moved_target_sends_it_back_to_the_line(self):
        lp = self.passed_by_the_line(once="test ! -f other")
        with patch.object(gate, "run_done_when", CHECKS):
            self.parked(lp)

    def test_its_own_once_runs_again_when_the_target_moves_during_delivery(self):
        lp = self.passed_by_the_line(once="test ! -f later")

        def moved():
            (self.owner / "later").write_text("merged during delivery\n")
            self.advance()
            return deliver.rejoin_line(lp, lp.upstream, "the PR's target moved")

        merge = Mock(side_effect=moved)
        with patch.object(gate, "run_done_when", CHECKS):
            self.assertFalse(deliver.join_line(lp, lp.upstream, merge))
        merge.assert_called_once_with()
        self.assertTrue(land.unchecked(lp.state["waiting_on"]))

    def test_rules_too_long_together_send_it_back_to_the_line(self):
        def rules(start="", end=""):
            return (f"---\nusers: none\ntests: true\n---\n{start}first\n"
                    + "one two three\n" * 99 + f"last\n{end}")

        lp = self.passed(once="test -f work.txt")
        (self.owner / "AGENTS.md").write_text(rules())
        self.advance()
        run.git(lp.wt, "fetch", "origin")
        run.git(lp.wt, "rebase", "origin/main")
        (lp.wt / "AGENTS.md").write_text(rules(start="Build\n"))
        run.git(lp.wt, "commit", "-am", "change")
        lp.state["review"].update(gitcall.commit_identity(lp.wt))
        self.parked(lp)
        lp.state["waiting_on"]["land"] = run.git(lp.wt, "rev-parse", "HEAD^{tree}")
        (self.owner / "AGENTS.md").write_text(rules(end="Review\n"))
        self.advance()
        self.parked(lp)

    def test_a_commit_made_while_parked_needs_its_own_review(self):
        lp = self.passed_by_the_line()
        (lp.wt / "draft").write_text("unreviewed\n")
        run.git(lp.wt, "add", ".")
        run.git(lp.wt, "commit", "-m", "next change")
        reviewed = dict(lp.state["review"])
        with self.assertRaises(turns.Exhausted):
            deliver.join_line(lp, lp.upstream, lambda: self.fail("delivered"))
        self.assertEqual(lp.state["review"], reviewed)

    def test_with_real_users_it_goes_back_to_the_line(self):
        self.parked(self.passed_by_the_line("real"))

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


if __name__ == "__main__":
    unittest.main()
