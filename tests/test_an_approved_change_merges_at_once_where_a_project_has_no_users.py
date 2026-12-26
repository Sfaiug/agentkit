"""Approval on a target without users delivers now, even after a conflict or an interruption."""

import fcntl
import json
import unittest
from unittest.mock import Mock, patch

import test_key_every_change_lands_through_the_whole_suite as whole
import test_merge_step as step
from agentkit import behind, change_rules, config, deliver, gitcall, history, land, record, roundloop, run, turns
from fixtures.clock import Clock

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

    def passed(self, users="none", kit="", once="true", body="", **files):
        _, self.owner, wt = step.make_repos(self.root)
        (self.owner / "AGENTS.md").write_text(f"---\nusers: {users}\ntests: true\n---\n{body}")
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

    def merge(self, lp):
        return deliver.push(lp) and deliver.do_merge(lp, step.URL, lp.upstream)

    def test_github_is_asked_ever_later_while_it_calls_an_up_to_date_head_behind(self):
        lp, asked, waits = self.passed(), [], []
        clock, run_id = Clock(waits.append), lp.state["run_id"]
        clock.time = lambda: 1000 + sum(waits)

        def gh(cwd, *args, **_kw):
            asked.append(args[:2])
            answers = {("pr", "merge"): (1, "Pull Request is not mergeable"), ("pr", "view"): (0, "BEHIND")}
            return answers.get(args[:2], (0, json.dumps("Work")))

        with patch.object(gitcall, "gh", side_effect=gh), patch.object(deliver, "time", clock), \
                patch.object(history, "time", clock):
            history.start_run(run_id, repo="acme")
            history.open_step(run_id, "merge", 990)
            self.assertFalse(deliver.join_line(lp, lp.upstream, lambda: self.merge(lp)))
            history.close_step(run_id, clock.time() + 5)
        self.assertEqual(waits, [60, 300, 900])
        self.assertEqual(history.get(run_id)["merge_seconds"], 15)     # the waits are no work
        self.assertEqual(asked.count(("pr", "merge")), 5)
        self.assertEqual((lp.state["state"], lp.state["error"]), ("waiting", "the PR is BEHIND"))
        self.assertTrue(land.green_delivery(lp.state["waiting_on"]))

    def test_a_target_that_moved_is_tried_at_once_and_our_own_merge_owes_its_suite(self):
        lp, merges, waits, heads = self.passed(), [], [], []

        def gh(cwd, *args, **_kw):
            if "graphql" in args:
                return 0, json.dumps("Work")
            if args[:2] == ("pr", "merge"):
                merges.append(len(waits))
                heads.append(args[args.index("--match-head-commit") + 1])
                if len(merges) == 3:
                    (self.owner / "other").write_text("another change")
                    self.advance()
                return 1, step.IN_PROGRESS if len(merges) == 8 else step.NOT_YET
            if args[:2] == ("pr", "view"):
                return 0, "CLEAN" if len(merges) == 2 else "BEHIND"
            opened = step.on_github(self.root / "origin.git")
            run.git(self.owner, "fetch", "origin")
            run.git(self.owner, "merge", "--squash", "origin/ak/test")
            self.advance()
            return 0, opened

        with patch.object(gitcall, "gh", side_effect=gh), \
                patch.object(deliver, "time", Clock(waits.append)):
            deliver.join_line(lp, lp.upstream, lambda: self.merge(lp))
        self.assertEqual(merges, [0, 0, 0, 0, 0, 1, 2, 3])
        # A CLEAN retry on the same head still has to rejoin when the target moves.
        self.assertEqual(heads[1], heads[2])
        self.assertNotEqual(heads[2], heads[3])
        self.assertTrue(lp.state["on_target"])
        owed, = behind.owed(deliver.turn_path(lp, lp.upstream))
        self.assertEqual(owed["commit"], run.git(self.owner, "rev-parse", "HEAD"))

    def test_an_origin_replaced_while_github_refuses_is_not_read(self):
        lp = self.passed()
        lp.state.update(review_pr=step.URL, head_sha=lp.state["delivery_sha"])
        run.git(self.owner, "commit", "--allow-empty", "-m", "another repository's")
        tip = run.git(self.owner, "rev-parse", "HEAD")

        def refused():
            run.git(lp.wt, "remote", "set-url", "origin", str(self.owner))
            return deliver.rejoin_line(lp, lp.upstream, "the PR is BEHIND")

        self.assertFalse(deliver.join_line(lp, lp.upstream, refused))
        self.assertTrue(lp.state["merge_failed"])
        self.assertIn(lp.state["waiting_on"]["line"], lp.state["merge_note"])
        self.assertNotEqual(gitcall.git_out(lp.wt, "cat-file", "-e", tip)[0], 0)

    def test_own_once_still_needs_the_line(self):
        self.parked(self.passed(once="test -f work.txt"))

    def passed_by_the_line(self, users="none", once="true"):
        """It waited for the suite; as that passed, another change merged and the project has `users`."""
        lp = self.passed(users="real", once=once)
        self.parked(lp)
        lp.state["waiting_on"]["land"] = run.git(lp.wt, "rev-parse", "HEAD^{tree}")
        (self.owner / "AGENTS.md").write_text(f"---\nusers: {users}\ntests: true\n---\n")
        (self.owner / "other").write_text("merged meanwhile\n")
        self.advance()
        return lp

    def test_one_the_line_passed_lands_on_that_where_its_target_stood_still(self):
        lp = self.passed()
        lp.state["waiting_on"] = {"line": deliver.turn_path(lp, lp.upstream).name, "joined": 1,
                                  "land": run.git(lp.wt, "rev-parse", "HEAD^{tree}")}
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"]["where"], "landing")

    def test_one_the_line_passed_merges_though_its_target_moved(self):
        lp = self.passed_by_the_line()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: not deliver.owe_suite(lp.state, lp.wt)))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        owed, = behind.owed(deliver.turn_path(lp, lp.upstream))
        self.assertEqual(owed["run"], lp.state["run_id"])

    def test_one_the_line_passed_keeps_that_check_where_only_its_rebase_makes_the_same_tree(self):
        """The target took the branch's first commit, which a rebase skips and a merge conflicts on."""
        lp = self.passed(users="real", **{"work.txt": "work plus more\n"})
        self.parked(lp)
        (self.owner / "AGENTS.md").write_text("---\nusers: none\ntests: true\n---\n")
        (self.owner / "work.txt").write_text("work\n")
        self.advance()
        head = run.git(lp.wt, "rev-parse", "HEAD")
        run.git(lp.wt, "fetch", "origin")
        run.git(lp.wt, "rebase", "origin/main")
        lp.state["waiting_on"]["land"] = run.git(lp.wt, "rev-parse", "HEAD^{tree}")
        run.git(lp.wt, "reset", "--hard", head)
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"]["where"], "landing")

    def test_a_file_lying_in_the_checkout_joins_no_reviewed_pr(self):
        lp = self.passed_by_the_line()
        lp.state.update(review_pr=step.URL, head_sha=lp.state["delivery_sha"])
        (lp.wt / "draft.txt").write_text("unreviewed\n")
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})
        self.assertNotIn("draft.txt", run.git(lp.wt, "ls-tree", "--name-only", "HEAD").splitlines())

    def test_one_the_line_passed_names_the_suite_its_target_has_since_renamed(self):
        lp = self.passed_by_the_line()
        (self.owner / "AGENTS.md").write_text("---\nusers: none\ntests: test -d .\n---\n")
        self.advance()
        self.assertTrue(deliver.join_line(lp, lp.upstream, lambda: True))
        self.assertEqual(lp.state["final_check"], {"where": "behind"})

    def test_one_the_line_passed_goes_back_where_its_project_waits_for_the_suite(self):
        self.parked(self.passed_by_the_line("real"))

    def test_one_the_line_passed_goes_back_for_a_check_only_the_line_runs(self):
        self.parked(self.passed_by_the_line(once="test -f work.txt"))

    def test_one_the_line_passed_goes_back_with_a_commit_no_review_read(self):
        lp = self.passed_by_the_line()
        run.git(lp.wt, "commit", "--allow-empty", "-m", "start the next change")
        self.parked(lp)

    def test_one_the_line_passed_goes_back_where_its_rules_outgrow_their_limit_with_the_targets(self):
        rules, body = "---\nusers: {}\ntests: true\n---\n", "word\n" * 299
        lp = self.passed(users="real", body=body, **{"AGENTS.md": rules.format("real") + body + "more\n"})
        self.parked(lp)
        lp.state["waiting_on"]["land"] = lp.state["review"]["tree_sha"]
        (self.owner / "AGENTS.md").write_text(rules.format("none") + "one " + body)
        self.advance()
        self.parked(lp)
        self.assertIn("301 words", change_rules.rules_check(lp.wt, lp.base_sha))

    def test_one_the_line_passed_goes_back_where_its_rebase_drops_a_commit_the_target_reverted(self):
        lp = self.passed_by_the_line()
        run.git(self.owner, "fetch", "origin")
        run.git(self.owner, "fetch", str(lp.wt), "HEAD")
        run.git(self.owner, "cherry-pick", "FETCH_HEAD")
        run.git(self.owner, "revert", "--no-edit", "HEAD")
        run.git(self.owner, "push", "origin", "main")
        self.parked(lp)

    def test_a_branch_that_rewrites_the_suite_goes_through_the_line(self):
        self.parked(self.passed(**{"AGENTS.md": "---\nusers: none\ntests: test -d .\n---\n"}))

    def test_one_the_line_passed_goes_back_on_a_conflict_and_starts_no_fixer_in_its_slot(self):
        lp = self.passed_by_the_line()
        (self.owner / "work.txt").write_text("another's work\n")
        self.advance()
        with patch.object(turns, "call_retrying", side_effect=AssertionError):
            self.parked(lp)

    def refused_as_its_target_takes(self, path, text):
        """GitHub calls it BEHIND, as another change to `path` merged: it waits in the line anew."""
        lp, refused = self.passed_by_the_line(), []

        def refuse():
            refused.append((self.owner / path).write_text(text))
            self.advance()
            return deliver.rejoin_line(lp, lp.upstream, "the PR is BEHIND")

        with patch.object(turns, "call_retrying", side_effect=AssertionError):
            self.assertFalse(deliver.join_line(lp, lp.upstream, refuse))
        self.assertEqual(len(refused), 1)
        self.assertTrue(land.unchecked(lp.state["waiting_on"]))

    def test_one_the_line_passed_goes_back_on_a_conflict_after_github_refused_it(self):
        self.refused_as_its_target_takes("work.txt", "another's work\n")

    def test_one_the_line_passed_goes_back_where_its_project_gets_users_after_github_refused_it(self):
        self.refused_as_its_target_takes("AGENTS.md", "---\nusers: real\ntests: true\n---\n")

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

        with patch.object(gitcall, "gh", side_effect=gh), patch.object(deliver.time, "sleep"):
            deliver.join_line(lp, lp.upstream, lambda: self.merge(lp))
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
