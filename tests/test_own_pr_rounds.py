"""Own PRs carry findings across rounds, while other PRs get one review.

Offline, on the `fixtures.own_pr` stage: a real PR branch and remote; GitHub, the reviewer,
the fixer, seats and processes are fakes.  A push by hand between rounds is the next head
reviewed; a crash anywhere resumes without repeating a round.
"""

from contextlib import nullcontext
import os
from pathlib import Path
import shutil
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.hand_in import submitting
from fixtures.own_pr import BRANCH, OwnPr, URL, end_runs_going
from agentkit import config, deliver, gitcall, history, land, orch, round_tests, roundloop, run, watch, worker, worktrees
from agentkit import record


class OwnPrRounds(OwnPr):
    def test_fail_fix_pass_in_round_two_merges(self):
        state = self.review(["FAIL", "PASS"])
        self.assertTrue(state["merged"])
        self.assertEqual(state["state"], "pass")
        self.assertEqual([s["verdict"] for s in state["round_summaries"]], ["FAIL", "PASS"])
        self.assertEqual(len(self.fixes), 1)
        self.assertIn("defect 1", self.prompts[1])
        self.assertIn("re-proven by ak", self.prompts[1])
        self.assertEqual(self.sessions, [None, None])      # a new round resumes no reviewer's conversation
        self.assertEqual(self.events, ["event=COMMENT", "event=COMMENT"])
        self.assertEqual(len(self.merges), 1)
        self.assertEqual(self.merges[0][-1], self.heads[1])

    def test_three_fails_end_with_the_last_findings(self):
        # with no extra round for the one finding the third left
        record.save_state(self.run_dir, {**record.read_state(self.run_dir),
                                         "policy": {**config.policy(), "extra_rounds": 0}})
        state = self.review(["FAIL", "FAIL", "FAIL"])
        self.assertEqual(state["state"], "fail")
        self.assertEqual(len(state["round_summaries"]), 3)
        self.assertEqual(len(self.fixes), 2)
        self.assertIn("defect 2", self.prompts[2])
        self.assertFalse(state["merged"])
        self.assertEqual(self.merges, [])
        result = (self.run_dir / "result.md").read_text()
        self.assertIn("defect 3", result)
        self.assertNotIn("defect 1", result)
        self.assertEqual(self.notices, [])          # no round was handed back
        run.announce(state, self.run_dir, lambda _: None, self.cfg)
        self.assertIn("defect 3", self.notices[-1])
        self.assertIn("Next: split the task.", self.notices[-1])

    def test_a_resume_of_a_review_that_ended_fail_spends_no_extra_round(self):
        # ended after three with one finding left, as a review did before it could go on
        self.test_three_fails_end_with_the_last_findings()
        saved = record.read_state(self.run_dir)
        saved.update(state="queued", pid=999999991, recovery_pending=True,
                     policy={**saved["policy"], "extra_rounds": 2})
        record.save_state(self.run_dir, saved)
        with self.assertRaisesRegex(config.Error, "3 review rounds spent on PR #7 across 1 run"):
            self.review(["FAIL", "FAIL", "FAIL", "PASS"])
        self.assertEqual((len(self.prompts), len(self.fixes)), (3, 2))

    def test_an_extra_round_cut_off_before_its_review_is_reviewed_on_its_resume(self):
        def dies_in_round_four(*_args, **_kw):
            if record.read_state(self.run_dir).get("own_pr_round_pending") == 4:
                raise InterruptedError("the process died before the fourth review")
            return {}

        with patch.object(run, "collect_usage", side_effect=dies_in_round_four), \
                self.assertRaises(InterruptedError):
            self.review(["FAIL", "FAIL", "FAIL", "PASS"])
        self.assertNotIn("own_pr_wait", record.read_state(self.run_dir))
        state = self.review(["FAIL", "FAIL", "FAIL", "PASS"])
        self.assertEqual([s["verdict"] for s in state["round_summaries"]], ["FAIL"] * 3 + ["PASS"])
        self.assertTrue(state["merged"])
        self.assertEqual(self.merges[0][-1], self.heads[3])

    def test_a_pr_closed_during_the_fix_ends_the_run(self):
        fix = self.fix

        def closing(lp):
            fix(lp)
            self.pr["state"] = "CLOSED"

        self.fix = closing
        state = self.review(["FAIL"])
        self.assertEqual(state["state"], "fail")
        self.assertEqual((len(self.fixes), len(self.prompts)), (1, 1))
        self.assertIsNotNone(state["finished_at"])
        self.assertIn("closed", state["error"].lower())
        self.assertIn("defect 1", (self.run_dir / "result.md").read_text())
        self.assertEqual(self.merges, [])
        self.assertEqual(self.remote_head(), self.heads[0])      # nothing is pushed to a closed PR

    def test_other_pr_fail_keeps_its_single_review(self):
        self.pr["author"] = "contributor"
        state = self.review(["FAIL"])
        self.assertEqual(state["state"], "fail")
        self.assertEqual(state["rounds"], 1)
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.fixes, [])
        self.assertEqual(self.events, ["event=REQUEST_CHANGES"])
        self.assertIn("\nNext: read the result\n", (self.run_dir / "result.md").read_text())
        run.announce(state, self.run_dir, lambda _: None, self.cfg)
        self.assertIn("Next: read the result.", self.notices[-1])

    def test_a_crash_in_the_fixer_turn_resumes_it_without_repeating_the_review(self):
        fix = self.fix

        def dies_first(lp):
            if len(self.fixes) == 1:
                raise InterruptedError("fixture: the loop died mid-turn")
            fix(lp)

        self.fix = dies_first
        with self.assertRaises(InterruptedError):
            self.review(["FAIL", "PASS"])
        saved = record.read_state(self.run_dir)
        self.assertEqual(saved["own_pr_wait"], self.heads[0])
        self.assertEqual(len(saved["round_summaries"]), 1)
        saved.update(state="queued", pid=999999991)
        record.save_state(self.run_dir, saved)
        state = self.review(["FAIL", "PASS"])
        self.assertTrue(state["merged"])
        self.assertEqual((len(self.prompts), len(self.fixes)), (2, 2))
        self.assertEqual(self.notices, [])

    def test_a_github_read_that_fails_before_the_fix_is_retried_from_the_fix(self):
        gh_json = self.gh_json

        def unavailable(cwd, *args, **kw):
            if args[:4] == ("api", "--hostname", "github.com", "repos/acme/widget/pulls/7"):
                return None, "fixture: GitHub unavailable"
            return gh_json(cwd, *args, **kw)

        with patch.object(deliver, "gh_json", side_effect=unavailable), self.assertRaises(config.Error):
            self.review(["FAIL", "PASS"])
        self.assertEqual(self.fixes, [])
        self.assertEqual(record.read_state(self.run_dir)["own_pr_wait"], self.heads[0])
        state = self.review(["FAIL", "PASS"])
        self.assertTrue(state["merged"])
        self.assertEqual((len(self.prompts), len(self.fixes)), (2, 1))

    def assert_resumed_post_finishes_round_one(self):
        saved = record.read_state(self.run_dir)
        self.assertEqual(len(saved["round_summaries"]), 1)
        saved.update(state="queued", pid=999999991)
        record.save_state(self.run_dir, saved)
        state = self.review(["FAIL", "PASS"])
        self.assertTrue(state["merged"])
        self.assertEqual([(s["round"], s["head_sha"]) for s in state["round_summaries"]],
                         [(1, self.heads[0]), (2, self.heads[1])])
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(self.notices, [])
        self.assertEqual(len(self.fixes), 1)
        self.assertEqual(self.merges[0][-1], self.heads[1])

    def test_killed_while_posting_resumes_the_recorded_round(self):
        def killed(cwd, *args, **_kw):
            if args[0] == "api":
                raise InterruptedError("fixture: loop died while posting")
            return self.gh(cwd, *args)

        with patch.object(gitcall, "gh", side_effect=killed), self.assertRaises(InterruptedError):
            self.review(["FAIL", "PASS"])
        self.assert_resumed_post_finishes_round_one()
        self.assertEqual(self.events, ["event=COMMENT", "event=COMMENT"])

    def test_killed_after_posting_resumes_before_the_fix(self):
        post = run.post_review

        def killed(lp, url, verdict, **_kw):
            post(lp, url, verdict)
            raise InterruptedError("fixture: loop died after posting")

        with patch.object(run, "post_review", side_effect=killed), self.assertRaises(InterruptedError):
            self.review(["FAIL", "PASS"])
        self.assert_resumed_post_finishes_round_one()
        self.assertEqual(self.events, ["event=COMMENT", "event=COMMENT"])

    def test_failed_post_retries_without_spending_another_round(self):
        with patch.object(gitcall, "gh", return_value=(1, "HTTP 502: fixture")):
            state = self.review(["FAIL", "PASS"])
        self.assertEqual(state["state"], "error")
        self.assertTrue(worktrees.resume_holds_tree(state, self.run_dir))
        self.assert_resumed_post_finishes_round_one()

    def test_round_three_pass_with_a_failed_post_can_still_merge(self):
        def failed(cwd, *args, **_kw):
            if args[0] == "api" and len(self.prompts) == 3:
                return 1, "HTTP 502: fixture"
            return self.gh(cwd, *args)

        with patch.object(gitcall, "gh", side_effect=failed):
            state = self.review(["FAIL", "FAIL", "PASS"])
        self.assertEqual(state["state"], "error")
        state = self.review(["FAIL", "FAIL", "PASS"])
        self.assertTrue(state["merged"])
        self.assertEqual([s["verdict"] for s in state["round_summaries"]], ["FAIL", "FAIL", "PASS"])
        self.assertEqual(len(self.prompts), 3)
        self.assertEqual(self.merges[0][-1], self.heads[2])

    def assert_moved_round_merges(self, state):
        self.assertEqual(state["state"], "pass")
        self.assertTrue(state["merged"])
        self.assertNotIn("own_pr_round_pending", state)
        self.assertEqual([(s["round"], s["head_sha"]) for s in state["round_summaries"]],
                         list(enumerate(self.heads[:3], 1)))
        self.assertEqual(len(self.prompts), 3)
        self.assertEqual(self.events, ["event=COMMENT", "event=COMMENT"])
        self.assertEqual(len(self.merges), 1)
        self.assertEqual(self.merges[0][-1], self.heads[2])
        self.assertEqual(len(self.fixes), 1)           # round two's fix; the hand push needed none
        self.assertEqual(self.notices, [])

    def test_a_push_by_hand_during_the_review_is_what_the_next_round_judges(self):
        def moved(*args, **kw):
            answer = self.reviewer(*args, **kw)
            if len(self.prompts) == 2:
                self.hand_push(2)
            return answer

        with patch.object(worker, "call", side_effect=submitting(moved)):
            state = self.review(["FAIL", "FAIL", "PASS"])
        self.assert_moved_round_merges(state)
        self.assertIn("defect 2", self.prompts[2])          # round two's finding, re-proven on the pushed head
        self.assertIn("re-proven by ak", self.prompts[2])

    def test_a_push_by_hand_during_a_pass_is_reviewed_before_merging(self):
        def moved(*args, **kw):
            answer = self.reviewer(*args, **kw)
            if len(self.prompts) == 2:
                self.hand_push(2)
            return answer

        with patch.object(worker, "call", side_effect=submitting(moved)):
            state = self.review(["FAIL", "PASS", "PASS"])
        self.assert_moved_round_merges(state)

    def test_pending_round_resumes_after_a_push_by_hand_during_the_review(self):
        def killed(lp, url, verdict, **_kw):
            if len(self.prompts) == 2:
                self.hand_push(2)
                raise InterruptedError("fixture: loop died before posting the moved head")
            return post(lp, url, verdict)

        post = run.post_review
        with patch.object(run, "post_review", side_effect=killed), self.assertRaises(InterruptedError):
            self.review(["FAIL", "FAIL", "PASS"])
        self.assertEqual(record.read_state(self.run_dir)["own_pr_round_pending"], 2)
        self.assert_moved_round_merges(self.review(["FAIL", "FAIL", "PASS"]))
        self.assertIn("defect 2", self.prompts[2])

    def test_failed_post_resumes_on_a_new_head(self):
        def failed(cwd, *args, **_kw):
            if args[0] == "api" and len(self.prompts) == 2:
                return 1, "HTTP 502: fixture"
            return self.gh(cwd, *args)

        with patch.object(gitcall, "gh", side_effect=failed):
            state = self.review(["FAIL", "PASS", "PASS"])
        self.assertEqual(state["state"], "error")
        self.hand_push(2)
        self.assert_moved_round_merges(self.review(["FAIL", "PASS", "PASS"]))

    def test_closed_pr_settles_a_pending_round(self):
        with patch.object(gitcall, "gh", return_value=(1, "HTTP 502: fixture")):
            self.assertEqual(self.review(["FAIL"])["state"], "error")
        self.pr["state"] = "CLOSED"
        state = self.review(["FAIL"])
        self.assertEqual(state["state"], "fail")
        self.assertIsNotNone(state["finished_at"])
        self.assertNotIn("own_pr_round_pending", state)
        self.assertIn("closed", state["error"].lower())
        self.assertIn("defect 1", (self.run_dir / "result.md").read_text())
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.fixes, [])
        self.assertEqual(self.events, [])
        self.assertEqual(self.merges, [])

    def test_a_push_by_hand_during_round_three_ends_without_a_fourth_review(self):
        def moved(*args, **kw):
            answer = self.reviewer(*args, **kw)
            if len(self.prompts) == 3:
                self.hand_push(3)
            return answer

        with patch.object(worker, "call", side_effect=submitting(moved)):
            state = self.review(["FAIL", "FAIL", "PASS"])
        self.assertEqual(state["state"], "fail")
        self.assertIsNotNone(state["finished_at"])
        self.assertNotIn("own_pr_round_pending", state)
        self.assertIn("head changed", state["error"])
        self.assertEqual(len(self.prompts), 3)
        self.assertEqual(self.merges, [])

    def test_killed_after_merge_settles_without_another_merge(self):
        merge = run.merge_own_pr

        def killed(lp, url, **_kw):
            merge(lp, url)
            self.pr["state"] = "MERGED"
            raise InterruptedError("fixture: loop died after merging")

        with patch.object(run, "merge_own_pr", side_effect=killed), self.assertRaises(InterruptedError):
            self.review(["FAIL", "PASS"])
        state = self.review(["FAIL", "PASS"])
        self.assertEqual(state["state"], "pass")
        self.assertTrue(state["merged"])
        self.assertFalse(state.get("merge_failed"))
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(len(self.merges), 1)

    def test_a_crash_before_the_new_heads_review_leaves_it_to_be_reviewed(self):
        def dies_once_checked_out(*_args, **_kw):
            if record.read_state(self.run_dir).get("head_sha") == self.heads[1]:
                raise InterruptedError("the process died before the new head's review")
            return {}

        with patch.object(run, "collect_usage", side_effect=dies_once_checked_out), self.assertRaises(InterruptedError):
            self.review(["FAIL", "PASS"])
        state = record.read_state(self.run_dir)
        self.assertEqual(run.git(state["worktree"], "rev-parse", "HEAD"), self.heads[1])
        self.assertNotIn("review", state)      # the old head's review went with its round
        state = self.review(["FAIL", "PASS"])
        self.assertTrue(state["merged"])
        self.assertEqual((len(self.prompts), len(self.fixes)), (2, 1))

    def test_a_crash_right_after_checking_out_the_new_head_is_resumed(self):
        git = run.git

        def dies_after_reset(cwd, *args, **kw):
            result = git(cwd, *args, **kw)
            # the review checkout's reset onto the pushed fix, not the fixer's own
            if args == ("reset", "--hard", self.heads[1]) and self.remote_head() == self.heads[1]:
                raise InterruptedError("the process died after the reset, before recording it")
            return result

        with patch.object(run, "git", side_effect=dies_after_reset), \
                self.assertRaises(InterruptedError):
            self.review(["FAIL", "PASS"])
        state = self.review(["FAIL", "PASS"])
        self.assertEqual(state["head_sha"], self.heads[1])
        self.assertTrue(state["merged"])

    def test_an_own_prs_first_review_is_refused_past_the_ceiling(self):
        self.hand_push(1)                               # 5000 added lines of fence.txt
        with patch.object(run, "ready_order", return_value=[]):     # decided from git alone: no reviewer is picked first
            state = self.review([])
        self.assertEqual((state["state"], state["verdict"]), ("blocked", "BLOCKED"))
        self.assertIn("PR #7 adds 5000 lines", state["error"])
        self.assertIn("Write it as a task", state["blocked"])
        self.assertEqual((self.prompts, self.merges), ([], []))

    def test_a_checks_only_own_pr_is_still_held_to_the_seat_size_cap(self):
        for label, extra in (("review_rounds_zero", {"policy": {"review_rounds": 0}}),
                             ("no_reviewers", {"reviewers": []})):
            with self.subTest(mode=label):
                self.hand_push(1)                       # 5000 added lines of fence.txt
                run_dir = config.RUNS / f"checks-only-over-{label}"
                run_dir.mkdir()
                (run_dir / "log.txt").touch()
                run.capture_launch(run_dir, {"--review-pr": URL})
                with record.record(run_dir) as saved:
                    saved.update(extra)
                with patch.object(run, "verify_work", side_effect=AssertionError("verified")):
                    state = run.review_pr(self.cfg, run_dir, URL,
                                          {"--review": None, "--review-pr": URL}, lambda _: None)
                self.assertEqual((state["state"], state["verdict"]), ("blocked", "BLOCKED"))
                self.assertIn("PR #7 adds 5000 lines", state["error"])
                self.assertEqual((self.prompts, self.merges), ([], []))
        # within the seat cap a checks-only run lands without recording a first-review size
        self.hand_push(0)
        with record.record(self.run_dir) as saved:
            saved["policy"] = {"review_rounds": 0}
        state = self.review([])
        self.assertEqual((state["state"], state["merged"]), ("pass", True))
        self.assertIsNone(history.get(self.run_dir.name)["first_review_lines"])

    def test_a_checks_only_landing_fix_may_grow_past_the_seat_size_cap(self):
        with record.record(self.run_dir) as saved:
            saved["policy"] = {"review_rounds": 0, "orchestrator_lines": 1}
        run.preflight(self.run_dir, {"--review-pr": URL}, lambda _: None)
        attempts = []

        def verify(lp):
            lp.validation = gitcall.commit_identity(lp.wt)
            return True, ""

        def landing_step(lp, _upstream, _deliver):
            attempts.append(lp.state["head_sha"])
            if len(attempts) == 1:
                failure = self.run_dir / "red.log"
                failure.write_text("required checks failed: fixture\n")
                return deliver.fail_pr_landing(lp, {"line": failure.read_text().strip(),
                                                    "log": str(failure)})
            lp.state["merged"] = True
            return True

        def repair(lp):
            with (lp.wt / "fence.txt").open("a") as path:
                path.write("ready\n")
            gitcall.git(lp.wt, "commit", "-qam", "Repair the landing check")

        with patch.object(self, "fix", side_effect=repair), \
                patch.object(run, "verify_work", side_effect=verify), \
                patch.object(deliver, "join_line", side_effect=landing_step):
            state = self.review([])
        self.assertEqual(len(self.fixes), 1)
        self.assertEqual((state["state"], state["merged"], len(attempts)), ("pass", True, 2),
                         state.get("error"))

    def test_a_later_review_of_the_pr_in_a_new_run_reviews_what_the_fix_left(self):
        earlier = config.RUNS / "own-pr-earlier"        # an earlier run spent round 1 on this PR
        earlier.mkdir()
        record.save_state(earlier, {"run_id": earlier.name, "state": "blocked", "review_pr": URL, "pr": URL,
                                    "launched_session": "fix-api", "own_pr": True,
                                    "round_summaries": [{"round": 1, "verdict": "FAIL", "summary": ""}]})
        self.hand_push(1)                               # the fix left 5000 added lines
        self.assertEqual(self.review(["PASS"])["verdict"], "PASS")

    def test_a_round_under_way_elsewhere_is_no_review_of_the_pr(self):
        earlier = config.RUNS / "own-pr-earlier"        # holds round 1, with no verdict yet
        earlier.mkdir()
        record.save_state(earlier, {"run_id": earlier.name, "state": "running", "review_pr": URL, "pr": URL,
                                    "step": "executor", "step_round": 1, "round_summaries": []})
        self.hand_push(1)                               # 5000 added lines of fence.txt
        state = self.review(["PASS"])
        self.assertEqual((state["state"], self.prompts), ("blocked", []))

    def test_a_seat_renamed_mid_review_keeps_its_name_through_a_blocked_ending(self):
        def blocked(lp, *_a, **_kw):
            with record.record(lp.run_dir) as current:      # the seat is renamed during the review
                current["launched_session"] = "fix-api-renamed"
            raise run.Blocked("no reviewer can run", "## Blocked\n\nno reviewer can run")
        with patch.object(run, "review", side_effect=blocked):
            self.review([])
        state = record.read_state(self.run_dir)
        self.assertEqual((state["state"], state["launched_session"]), ("blocked", "fix-api-renamed"))

    def test_a_head_change_before_posting_a_rescoped_round_keeps_the_rescope_reason(self):
        with record.record(self.run_dir) as saved:
            saved["policy"] = {**config.policy(), "rescope_findings": 1}
        post = run.post_review

        def moved(lp, url, verdict):
            if lp.rnd == 1:
                self.hand_push(1)
            return post(lp, url, verdict)

        with patch.object(run, "post_review", moved):
            state = self.review(["FAIL", "PASS"])
        why = "The review left 1 blocking finding, at or past rescope_findings = 1: rescope the task."
        self.assertEqual((state["state"], state["rounds"], state["error"]), ("fail", 1, why))
        self.assertEqual((len(self.prompts), self.fixes), (1, []))
        self.assertIn(why, (self.run_dir / "result.md").read_text())

    def test_somebody_elses_pr_is_reviewed_whatever_its_size(self):
        self.pr.update(author="stranger")
        self.hand_push(1)
        state = self.review(["PASS"])
        self.assertEqual(state["verdict"], "PASS")
        self.assertEqual(len(self.prompts), 1)

    def test_chosen_tests_changing_tracked_files_are_saved_and_restored(self):
        def dirty(lp, named, head):
            (lp.wt / "fence.txt").write_text("dirty from tests\n")
            return True, "$ suite\n[exit 0]"

        with patch.object(round_tests, "chosen", return_value=("true", ["tests/often.sh"])), \
                patch.object(roundloop, "chosen_tests", side_effect=dirty):
            state = self.review(["PASS"])
        self.assertEqual((state["state"], state["verdict"], state["merged"]), ("pass", "PASS", True))
        self.assertIn("dirty from tests", (self.run_dir / "tests-changes.patch").read_text())
        self.assertEqual(run.git(state["worktree"], "status", "--porcelain"), "")

    def test_review_cleanup_ignores_an_inherited_checkout_at_the_same_head(self):
        wt = self.root / "review"
        self.git("worktree", "add", "--detach", str(wt), "HEAD")
        lp = SimpleNamespace(wt=wt, run_dir=self.run_dir, log=print, state={"head_sha": self.heads[-1]})
        owner = self.repo / "fence.txt"
        owner.write_text("owner staged\n")
        self.git("add", "fence.txt")
        owner.write_text("owner working\n")
        patch_path = self.run_dir / "tests-changes.patch"
        inherited = {"GIT_DIR": str(self.repo / ".git"), "GIT_WORK_TREE": str(self.repo),
                     "GIT_INDEX_FILE": str(self.repo / ".git/index")}
        with patch.dict(os.environ, inherited):
            roundloop.restore_review_checkout(lp, "tests")
            self.assertFalse(patch_path.exists())
            (wt / "fence.txt").write_text("generated by tests\n")
            roundloop.restore_review_checkout(lp, "tests")
        self.assertIn("+generated by tests", patch_path.read_text())
        self.assertEqual(run.git(wt, "status", "--porcelain"), "")
        self.assertEqual(self.git("show", ":fence.txt"), "owner staged")
        self.assertEqual(owner.read_text(), "owner working\n")
        run.git(wt, "checkout", "--detach", self.heads[0])
        with patch.dict(os.environ, inherited), self.assertRaisesRegex(config.Error, "HEAD changed"):
            roundloop.restore_review_checkout(lp, "reviewer")

    def test_chosen_tests_moving_head_end_the_run_with_restore_error(self):
        def move_head(lp, named, head):
            run.git(lp.wt, "-c", "user.name=A", "-c", "user.email=a@b", "commit", "--allow-empty", "-qm", "moved")
            return True, "$ suite\n[exit 0]"

        with patch.object(round_tests, "chosen", return_value=("true", ["tests/often.sh"])), \
                patch.object(roundloop, "chosen_tests", side_effect=move_head):
            with self.assertRaisesRegex(config.Error, "review checkout HEAD changed during tests"):
                self.review(["PASS"])
        self.assertEqual(self.merges, [])

    def _sibling_checkout(self):
        sibling = self.root / "sibling"
        run.git(self.root, "clone", "-q", str(self.repo), str(sibling))
        draft = sibling / "fence.txt"
        draft.write_text("owner staged\n")
        run.git(sibling, "add", "fence.txt")
        draft.write_text("owner working\n")
        (sibling / "draft").write_text("owner\n")
        idx = sibling / ".git" / "index"
        inherited = {
            "GIT_DIR": str(sibling / ".git"),
            "GIT_COMMON_DIR": str(sibling / ".git"),
            "GIT_WORK_TREE": str(sibling),
            "GIT_IMPLICIT_WORK_TREE": "1",
            "GIT_INDEX_FILE": str(idx),
            "GIT_PREFIX": "sub/",
            "GIT_CONFIG": str(sibling / ".git" / "config"),
        }
        self.assertEqual(set(inherited), {*gitcall.WORKTREE_ENV, "GIT_CONFIG"})

        def snapshot():
            files = [("index", idx), ("config", sibling / ".git" / "config"),
                     ("file", draft), ("extra", sibling / "draft"), ("HEAD", sibling / ".git" / "HEAD")]
            return [(k, p.read_bytes() if p.exists() else None) for k, p in files] + [
                ("refs", run.git(sibling, "show-ref"))]

        return inherited, snapshot

    def test_pr_review_ignores_inherited_and_project_git_env_through_fix_checks_and_cleanup(self):
        inherited, snapshot = self._sibling_checkout()
        project_env = config.ENV / f"{self.repo.name}.env"
        cases = (
            ("index", {"GIT_INDEX_FILE": inherited["GIT_INDEX_FILE"]}, ["PASS"]),
            ("dir", {"GIT_DIR": inherited["GIT_DIR"]}, ["PASS"]),
            ("config", {"GIT_CONFIG": inherited["GIT_CONFIG"]}, ["PASS"]),
            ("all", inherited, ["FAIL", "PASS"]),
            ("project", {}, ["FAIL", "PASS"]),
        )
        for case, extra, verdicts in cases:
            with self.subTest(case=case):
                for entry in list(config.RUNS.iterdir()):
                    if entry.is_dir():
                        shutil.rmtree(entry)
                self.hand_push(0)
                for items in (self.prompts, self.fixes, self.merges, self.events,
                              self.reviewers, self.fix_names, self.sessions):
                    items.clear()
                self.run_dir = config.RUNS / f"own-pr-env-{case}"
                self.run_dir.mkdir()
                (self.run_dir / "log.txt").touch()
                run.capture_launch(self.run_dir, {"--review-pr": URL})
                project_env.unlink(missing_ok=True)
                if case == "project":
                    config.ENV.mkdir(exist_ok=True, parents=True)
                    project_env.write_text(
                        "".join(f"{k}={v}\n" for k, v in inherited.items())
                        + "ACME_PROJECT_VAR=kept\n")
                env = {**extra, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "acme.requested",
                       "GIT_CONFIG_VALUE_0": "retained"}
                before = snapshot()
                expected_head = self.heads[len(verdicts) - 1]
                proof = []

                def dirty(lp, named, head):
                    self.assertEqual(run.git(lp.wt, "config", "--get", "acme.requested"), "retained")
                    if case == "project":
                        self.assertEqual(os.environ.get("ACME_PROJECT_VAR"), "kept")

                    def probe():
                        proof.append((
                            run.git(lp.wt, "rev-parse", "HEAD"),
                            run.git(lp.wt, "rev-parse", "--show-toplevel") == str(lp.wt),
                            not any(k in os.environ for k in inherited),
                        ))

                    worker_thread = threading.Thread(target=probe)
                    worker_thread.start()
                    worker_thread.join(10)
                    self.assertFalse(worker_thread.is_alive())
                    (lp.wt / "fence.txt").write_text("dirty from tests\n")
                    return True, "$ suite\n[exit 0]"

                with patch.dict(os.environ, env), \
                        patch.object(round_tests, "chosen", return_value=("true", ["tests/often.sh"])), \
                        patch.object(roundloop, "chosen_tests", side_effect=dirty):
                    original = {k: os.environ.get(k) for k in inherited}
                    state = self.review(verdicts)
                    self.assertEqual({k: os.environ.get(k) for k in inherited}, original)
                self.assertTrue(state["merged"])
                self.assertEqual(state["head_sha"], expected_head)
                self.assertEqual(len(self.prompts), len(verdicts))
                self.assertEqual(proof, [(self.heads[i], True, True) for i in range(len(verdicts))])
                self.assertIn("dirty from tests", (self.run_dir / "tests-changes.patch").read_text())
                self.assertEqual(run.git(state["worktree"], "status", "--porcelain"), "")
                self.assertEqual(snapshot(), before)

        # Caller Git variables are also restored unchanged when review_pr fails with an error.
        with patch.dict(os.environ, {"GIT_DIR": inherited["GIT_DIR"],
                                     "GIT_CONFIG": inherited["GIT_CONFIG"]}), \
                patch.object(run, "pr_view", side_effect=config.Error("fixture failure")):
            original = {k: os.environ.get(k) for k in inherited}
            with self.assertRaisesRegex(config.Error, "fixture failure"):
                self.review(["PASS"])
            self.assertEqual({k: os.environ.get(k) for k in inherited}, original)

    def test_pr_background_preflight_ignores_inherited_and_project_git_env(self):
        inherited, snapshot = self._sibling_checkout()
        project_env = config.ENV / f"{self.repo.name}.env"
        cases = (
            ("all", inherited),
            ("index", {"GIT_INDEX_FILE": inherited["GIT_INDEX_FILE"]}),
            ("config", {"GIT_CONFIG": inherited["GIT_CONFIG"]}),
            ("project", {}),
        )
        for case, extra in cases:
            with self.subTest(case=case):
                project_env.unlink(missing_ok=True)
                if case == "project":
                    config.ENV.mkdir(exist_ok=True, parents=True)
                    project_env.write_text("".join(f"{k}={v}\n" for k, v in inherited.items()))
                env = {**extra, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "acme.requested",
                       "GIT_CONFIG_VALUE_0": "retained"}
                before = snapshot()
                child_env = []

                def record_spawn(*_args, **_kw):
                    child_env.append((
                        {k for k in inherited if k in os.environ},
                        os.environ.get("GIT_CONFIG_COUNT"),
                    ))
                    return 0

                end_runs_going()
                with patch.dict(os.environ, env), \
                        patch.object(run, "spawn_bg", side_effect=record_spawn):
                    original = {k: os.environ.get(k) for k in inherited}
                    before_runs = set(config.RUNS.iterdir())
                    run.review_pr_main(self.cfg, {"--review-pr": URL, "--review": None},
                                       {"--bg": True}, ["--review-pr", URL, "--bg"], None)
                    self.assertEqual({k: os.environ.get(k) for k in inherited}, original)
                self.assertEqual(child_env, [(set(), "1")])
                self.assertEqual(snapshot(), before)
                for created in set(config.RUNS.iterdir()) - before_runs:
                    if created.is_dir():
                        shutil.rmtree(created)

        # Preflight refusals still run against the PR checkout and restore caller Git variables on error.
        self.hand_push(1)
        before = snapshot()
        with patch.dict(os.environ, inherited):
            original = {k: os.environ.get(k) for k in inherited}
            why, spawned, _ = self.launch()
            self.assertEqual({k: os.environ.get(k) for k in inherited}, original)
        self.assertEqual(spawned, 0)
        self.assertIn("PR #7 adds 5000 lines", why)
        self.assertEqual(snapshot(), before)

    def check_failed_landing_fetch(self, resume):
        private = "acme-unavailable-upload-pack"
        (config.ENV / "acme.env").write_text(
            "GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=remote.origin.uploadpack\n"
            f"GIT_CONFIG_VALUE_0={private}\n")
        if resume:
            with patch.object(gitcall, "gh", return_value=(1, "HTTP 502")):
                self.assertEqual(self.review(["PASS"])["state"], "error")
        write = record._write_state

        def observe(directory, *args, **kwargs):
            written = write(directory, *args, **kwargs)
            if written and directory == self.run_dir:
                self.assertNotIn(private, (directory / "run.json").read_text())
            return written

        self.verdicts = ["PASS"]
        with patch.object(record, "_write_state", observe), \
                patch.object(deliver, "join_line", run.join_line), patch.object(land, "start_line"):
            state = run.review_pr(self.cfg, self.run_dir, URL, {"--review": None, "--review-pr": URL},
                                  run.logger(self.run_dir))
        self.assertFalse(state["merged"])
        self.assertTrue(state["merge_failed"])
        self.assertIn("git fetch origin failed", state["merge_note"])
        self.assertNotIn(private, (self.run_dir / "log.txt").read_text())

    def test_landing_fetch_keeps_project_settings_out_of_every_write(self):
        self.check_failed_landing_fetch(False)

    def test_resumed_landing_fetch_keeps_project_settings_out_of_every_write(self):
        self.check_failed_landing_fetch(True)

    def test_explicit_fetch_settings_stay_out_of_checked_and_stopped_errors(self):
        key = "remote.origin.uploadpack"
        # Git echoes the missing command. The second name triggers the prompt detector.
        for private, error in (("acme-unavailable-upload-pack", config.Error),
                               ("acme-unavailable-askpass", gitcall.Stopped)):
            indexed = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": key, "GIT_CONFIG_VALUE_0": private}
            for env in (indexed, {k.encode(): v.encode() for k, v in indexed.items()},
                        {b"GIT_CONFIG_PARAMETERS": f"'{key}={private}'".encode()}):
                with self.subTest(env=env):
                    with self.assertRaisesRegex(error, "git fetch origin") as caught:
                        gitcall.fetch(self.repo, "origin", check=True, env=env)
                    self.assertIs(type(caught.exception), error)
                    self.assertNotIn(private, str(caught.exception))

    def test_unchecked_fetch_stops_without_exposing_stdout_or_stderr(self):
        private = "acme-unavailable-upload-pack"
        env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "remote.origin.uploadpack",
               "GIT_CONFIG_VALUE_0": private}
        with patch.object(gitcall, "tool_run", return_value=(1, private, "terminal prompts disabled")):
            with self.assertRaisesRegex(gitcall.Stopped, "git fetch origin stopped") as stopped:
                gitcall.fetch(self.repo, "origin", env=env)
        self.assertNotIn(private, str(stopped.exception))
        self.assertNotIn("terminal prompts disabled", str(stopped.exception))

    def test_fetch_keeps_raw_output_out_of_exceptions_only_with_inline_settings(self):
        private = "acme-unavailable-upload-pack"
        key = "remote.origin.uploadpack"
        with patch.dict(os.environ, GIT_CONFIG_PARAMETERS=f"'{key}={private}'"), \
                patch.object(run, "fetch", gitcall.fetch):
            code, out = gitcall.fetch(self.repo, "origin")
            self.assertNotEqual(code, 0)
            self.assertIn(private, out)
            with self.assertRaisesRegex(config.Error, "git fetch origin pull/7/head main failed") as pr:
                run.fetch_pr(self.repo, 7, "main", self.fail)
            self.assertNotIn(private, str(pr.exception))
            with self.assertRaisesRegex(config.Error, "git fetch origin failed") as checked:
                gitcall.fetch(self.repo, "origin", check=True)
            self.assertNotIn(private, str(checked.exception))

            self.git("config", key, "acme-local-uploader")
            for count in (None, "0", "00", "   0", "+0", b"-0"):
                env = {"GIT_CONFIG_PARAMETERS": None, "GIT_CONFIG_COUNT": count}
                with self.subTest(count=count), self.assertRaisesRegex(config.Error, "acme-local-uploader"):
                    gitcall.fetch(self.repo, "origin", check=True, env=env)

    def test_inline_values_leave_pull_ref_and_lock_retries_intact(self):
        lock = self.repo / ".git/refs/remotes/origin/main.lock"
        capped = gitcall.run_capped
        failures = []

        def publish_then_unlock(cmd, **kwargs):
            result = capped(cmd, **kwargs)
            if "fetch" in cmd:
                failures.append(result.returncode != 0)
                if len(failures) == 1:
                    self.git("push", "-q", "origin", f"{self.heads[0]}:refs/pull/7/head")
                    self.git("update-ref", "-d", "refs/remotes/origin/main")
                    lock.touch()
                else:
                    lock.unlink(missing_ok=True)
            return result

        with patch.dict(os.environ, GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="acme.profile",
                        GIT_CONFIG_VALUE_0="remote", GIT_CONFIG_KEY_1="apply.whitespace",
                        GIT_CONFIG_VALUE_1="error", LC_ALL="C"), \
                patch.object(gitcall, "run_capped", publish_then_unlock), \
                patch.object(run, "fetch", gitcall.fetch), \
                patch.object(run.turns, "transient_delay", return_value=0):
            run.fetch_pr(self.repo, 7, "main", lambda _: None)
        self.assertEqual(failures, [True, True, False])
        self.assertEqual(self.git("rev-parse", "origin/main"), self.git("rev-parse", "main"))

    def test_pr_cleanup_ignores_project_env_git_vars(self):
        objects = self.root / "objects.git"
        run.git(self.root, "init", "-q", "--bare", str(objects))
        payload = self.root / "manifest"
        payload.write_text("local resource\n")
        oid = run.git(objects, "hash-object", "-w", str(payload))
        self.git("checkout", "-q", self.heads[0])
        rules = self.repo / "AGENTS.md"
        rules.write_text(rules.read_text().replace(
            "health: none",
            "health: none\ncleanup: git restore --staged fence.txt && "
            f'printf "%s:%s:%s\\n" "$ACME_PROJECT_VAR" "$(git config --get acme.profile)" '
            f'"$(git cat-file blob {oid})"'))
        self.git("commit", "-qam", "Clean up generated output")
        self.heads[0] = self.git("rev-parse", "HEAD")
        self.hand_push(0)
        inherited, snapshot = self._sibling_checkout()
        config.ENV.mkdir(exist_ok=True, parents=True)
        (config.ENV / f"{self.repo.name}.env").write_text(
            "".join(f"{k}={v}\n" for k, v in inherited.items())
            + "ACME_PROJECT_VAR=kept\n"
            + "GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=acme.profile\nGIT_CONFIG_VALUE_0=fixture\n"
            + f"GIT_ALTERNATE_OBJECT_DIRECTORIES={objects}/objects\n")
        before = snapshot()
        self.verdicts = ["PASS"]
        with patch.dict(os.environ, inherited), \
                patch.object(run, "run_slot", return_value=nullcontext()), \
                patch.object(run, "own_unit", return_value=None), \
                patch.object(run.history, "Sampler"), \
                patch.object(run.history, "sample_rss", return_value=None), \
                patch.object(worker, "kill_marked"), \
                patch.object(run, "stop_run_tree"), \
                patch.object(run, "finish", return_value=0):
            original = {k: os.environ.get(k) for k in inherited}
            rc = run.review_pr_main(self.cfg, {"--review": None, "--review-pr": URL},
                                    {"--bg": False}, ["--review-pr", URL], self.run_dir)
            self.assertEqual({k: os.environ.get(k) for k in inherited}, original)
        self.assertEqual(rc, 0)
        self.assertTrue(record.read_state(self.run_dir)["merged"])
        self.assertIn("\nkept:fixture:local resource\n", (self.run_dir / "cleanup.log").read_text())
        self.assertEqual(snapshot(), before)

        # Non-PR task cleanup keeps its existing project .env behavior, including GIT_CONFIG.
        settings = self.root / "task-git-config"
        settings.write_text("[acme]\n    profile = task-profile\n")
        (config.ENV / f"{self.repo.name}.env").write_text(
            f"GIT_CONFIG={settings}\nGIT_ALTERNATE_OBJECT_DIRECTORIES={objects}/objects\n")
        task_wt = config.WT / "task-cleanup"
        run.git(self.repo, "worktree", "add", "-q", str(task_wt), "-b", "ak/task-cleanup", self.heads[0])
        task_dir = config.RUNS / "task-cleanup"
        task_dir.mkdir()
        (task_dir / "log.txt").touch()
        task_state = {"run_id": task_dir.name, "repo": str(self.repo), "worktree": str(task_wt),
                      "branch": "ak/task-cleanup", "state": "stopped", "verdict": "STOPPED",
                      "pid": os.getpid()}
        record.save_state(task_dir, task_state)
        with patch.object(worker, "kill_marked"):
            self.assertTrue(worktrees.stop_checkout(task_state, lambda _: None))
        self.assertIn("\n:task-profile:local resource\n", (task_dir / "cleanup.log").read_text())

    def test_pr_landing_ignores_sibling_git_config_in_project_env(self):
        other = self.root / "sibling"
        run.git(self.root, "clone", "-q", str(self.repo), str(other))
        run.git(other, "config", "acme.ready", "true")
        self.git("config", "acme.ready", "false")
        self.git("checkout", "-q", self.heads[0])
        rules = self.repo / "AGENTS.md"
        rules.write_text(rules.read_text().replace(
            "test -f fence.txt", 'test "$(git config --bool acme.ready)" = true'))
        self.git("commit", "-qam", "Require project readiness")
        self.heads[0] = self.git("rev-parse", "HEAD")
        self.hand_push(0)
        config.ENV.mkdir(exist_ok=True, parents=True)
        (config.ENV / "acme.env").write_text(f"GIT_CONFIG={other}/.git/config\n")
        self.verdicts = ["PASS"]
        state = run.review_pr_round(self.cfg, self.run_dir, URL,
                                    {"--review": None, "--review-pr": URL}, lambda _: None)
        self.assertFalse(state["merged"])
        self.assertEqual(self.merges, [])
        self.assertEqual(state["own_pr_wait"], self.heads[0])
        logs = [path.read_text() for path in self.run_dir.glob("lander-*.log")]
        self.assertTrue(any('test "$(git config --bool acme.ready)" = true\n[exit 1]' in text
                            for text in logs))


class ResumedGit(OwnPr):
    def setUp(self):
        self.checkout_for = run.checkout_for
        self._launch_resume, self._start_line = watch.launch_resume, land.start_line
        self.enterContext(patch.dict(os.environ))
        for key in list(os.environ):
            if key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")) or key in gitcall.CALLER_CONTROLS:
                del os.environ[key]
        super().setUp()
        self.project = config.ENV / "acme.env"
        self.stack.enter_context(patch.object(deliver, "join_line", run.join_line))
        self.stack.enter_context(patch.object(land, "start_line"))
        self.profiles = []

    def check_line(self, decision):
        state = self.review(["PASS", "PASS"])
        self.assertEqual(state["state"], "waiting", state.get("merge_note"))
        with patch.dict(os.environ), patch.object(record, "run_paths", return_value=[str(self.run_dir)]), \
                patch.object(record, "process_active", return_value=False):
            land.check_line(config.RUNS / state["waiting_on"]["line"])
        self.assertIn(decision, record.read_state(self.run_dir)["waiting_on"])

    def break_fence(self):
        self.git("checkout", "-q", self.heads[0])
        self.git("rm", "-q", "fence.txt")
        self.git("commit", "-qm", "Missing fence")
        self.heads[0] = self.git("rev-parse", "HEAD")
        self.hand_push(0)
        self.git("checkout", "HEAD^", "--", "fence.txt")
        self.git("commit", "-qm", "Restore fence")
        self.heads[1] = self.git("rev-parse", "HEAD")

    def profile(self, wt):
        self.profiles.append(tuple(run.git(wt, "config", "--get", key, check=False)
                                   for key in ("acme.profile", "acme.other")))

    def reviewer(self, cfg, name, body, workspace, *args, **kw):
        self.profile(workspace)
        return super().reviewer(cfg, name, body, workspace, *args, **kw)

    def fix(self, lp):
        self.profile(lp.wt)
        super().fix(lp)

    def test_interrupted_landing_fix_restores_the_overridden_caller_value(self):
        self.break_fence()
        os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="acme.profile", GIT_CONFIG_VALUE_0="acme-caller")
        self.project.write_text("GIT_CONFIG_VALUE_0=acme-project\n")
        self.check_line("fix")

        def interrupt(lp):
            self.profile(lp.wt)
            raise InterruptedError()

        with patch.object(self, "fix", interrupt), self.assertRaises(InterruptedError):
            self.review(["PASS"])
        self.assertEqual(self.profiles, [("acme-project", "")] * 2)
        self.assertEqual(self.git("config", "--get", "acme.profile"), "acme-caller")
        for value in ("acme-project", "acme-caller"):
            self.assertNotIn(value, (self.run_dir / "run.json").read_text())

    def test_fix_and_review_keep_the_surviving_pair_at_its_original_key(self):
        self.break_fence()
        settings = self.root / "defaults"
        settings.write_text("[acme]\nprofile=default\n")
        os.environ["GIT_CONFIG_GLOBAL"] = str(settings)
        self.project.write_text("GIT_CONFIG_COUNT=2\nGIT_CONFIG_KEY_0=acme.profile\n"
                                "GIT_CONFIG_KEY_1=acme.other\nGIT_CONFIG_VALUE_1=other\n")
        with patch.dict(os.environ, GIT_CONFIG_VALUE_0="isolated"):
            self.check_line("fix")
        self.assertEqual(self.review(["PASS", "PASS"])["state"], "waiting")
        self.assertEqual(self.profiles, [("isolated", "other"), ("default", "other"), ("default", "other")])
        self.assertNotIn("GIT_CONFIG_COUNT", os.environ)

    def test_count_alone_can_resume_without_the_original_pair(self):
        self.project.write_text("GIT_CONFIG_COUNT=1\n")
        with patch.dict(os.environ, GIT_CONFIG_KEY_0="acme.profile", GIT_CONFIG_VALUE_0="isolated"):
            self.check_line("land")
        self.assertEqual(self.profiles, [("isolated", "")])
        self.assertTrue(self.review(["PASS"])["merged"])

    def test_restart_prefers_the_saved_clone_and_uses_its_rewrite_before_reading_the_fix(self):
        self.break_fence()
        config.CODE.mkdir(exist_ok=True)
        self.repo = self.repo.rename(config.CODE / "widget")
        source = self.root / "acme-upstream/acme/widget.git"
        source.parent.mkdir(parents=True)
        source.symlink_to(self.remote)
        mirror = self.root / "acme-mirror.git"
        mirror.symlink_to(self.remote)
        self.git("remote", "set-url", "origin", str(source))
        (config.ENV / "widget.env").write_text(
            f"GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=url.{mirror}.insteadOf\nGIT_CONFIG_VALUE_0={source}\n")
        push = run.push_pr_branch

        def interrupt(*args):
            push(*args)
            raise InterruptedError()

        def view(url, **kw):
            self.assertEqual(self.git("remote", "get-url", "origin"), str(mirror))
            return self.view(url, **kw)

        with patch.object(run, "checkout_for", self.checkout_for):
            self.check_line("fix")
            with patch.object(run, "push_pr_branch", interrupt), self.assertRaises(InterruptedError):
                self.review(["PASS"])
            shutil.copytree(self.repo, config.CODE / "sandbox")
            (config.ENV / "sandbox.env").write_text(
                "GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=acme.profile\nGIT_CONFIG_VALUE_0=sandbox\n")
            with patch.object(run, "pr_view", view):
                self.check_line("land")
            state = self.review(["PASS", "PASS"])
        self.assertEqual(state["repo"], str(self.repo))
        self.assertEqual(self.profiles, [("", "")] * 3)
        self.assertTrue(state["merged"], state["merge_note"])
        self.assertEqual(self.git("remote", "get-url", "origin"), str(source))
        self.assertNotIn(str(mirror), (self.run_dir / "run.json").read_text())

    def test_invalid_caller_or_project_value_stays_out_of_git_errors(self):
        with patch.object(gitcall, "gh", return_value=(1, "HTTP 502")):
            self.assertEqual(self.review(["PASS"])["state"], "error")
        controls = dict(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.bare", GIT_CONFIG_VALUE_0="acme-invalid")
        for caller, project, error in (
                (controls, {}, config.Error),
                ({}, controls, config.Error),
                ({}, {"GIT_CONFIG_PARAMETERS": "'core.bare=acme-invalid-askpass'"}, gitcall.Stopped)):
            self.project.write_text("".join(f'{k}="{v}"\n' for k, v in project.items()))
            with self.subTest(project=project), patch.dict(os.environ, caller), \
                    patch.object(run, "pr_view", return_value={**self.pr, "headRefOid": self.heads[0]}):
                with self.assertRaisesRegex(error, "git rev-parse HEAD failed") as caught:
                    self.review(["PASS"])
                self.assertIs(type(caught.exception), error)
                self.assertNotIn("acme-invalid", str(caught.exception))
                self.assertNotIn("GIT_CONFIG_PARAMETERS", os.environ)

    def test_merge_retry_does_not_record_the_missing_mirror(self):
        source, mirror = self.root / "fork.git", self.root / "acme-private-fork.git"
        mirror.symlink_to(self.remote)
        self.project.write_text(
            f"GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=url.{mirror}.insteadOf\nGIT_CONFIG_VALUE_0={source}\n")
        self.check_line("land")

        def api(*args, **kw):
            current, why = self.gh_json(*args, **kw)
            if "head" in current:
                current["head"]["repo"]["clone_url"] = str(source)
            return current, why

        def flaky(cwd, *args, **kw):
            if args[:2] == ("pr", "merge") and mirror.exists():
                mirror.unlink()
                return 1, "HTTP 502"
            return self.gh(cwd, *args, **kw)

        with patch.object(deliver, "gh_json", api), patch.object(gitcall, "gh", flaky), \
                patch.object(run.turns, "transient_delay", return_value=0):
            state = self.review(["PASS"])
        self.assertIn("could not re-check the PR: cannot read the PR head from git", state["merge_note"])
        self.assertNotIn(mirror.name, (self.run_dir / "run.json").read_text())

    def test_automatic_landing_resume_and_pr_handoff_keep_caller_git_settings(self):
        launch, real_start = self._launch_resume, self._start_line
        for red in (False, True):
            with self.subTest(red=red):
                case = OwnPr()
                try:
                    case.setUp()
                    for key in list(gitcall.git_controls(os.environ)):
                        os.environ.pop(key, None)
                    if red:
                        case.git("checkout", "-q", case.heads[0])
                        case.git("rm", "-q", "fence.txt")
                        case.git("commit", "-qm", "Missing fence")
                        case.heads[0] = case.git("rev-parse", "HEAD")
                        case.hand_push(0)
                        os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="acme.profile",
                                          GIT_CONFIG_VALUE_0="caller")
                        project = "GIT_CONFIG_VALUE_0=project\n"
                    else:
                        mirror = case.root / "acme-mirror.git"
                        mirror.symlink_to(case.remote)
                        project = (f"GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=url.{mirror}.insteadOf\n"
                                   f"GIT_CONFIG_VALUE_0={case.remote}\n")
                    (config.ENV / "acme.env").write_text(project)
                    incoming = gitcall.git_controls(os.environ)
                    case.resume.side_effect = launch
                    case.stack.enter_context(patch.object(deliver, "join_line", run.join_line))
                    case.stack.enter_context(patch.object(land, "start_line"))
                    state = case.review(["PASS"])
                    self.assertEqual(state["state"], "waiting")
                    turn = config.RUNS / state["waiting_on"]["line"]
                    with patch.object(orch, "start_in_slice", return_value=os.getpid()) as starts, \
                            patch.object(record, "run_paths", return_value=[str(case.run_dir)]), \
                            patch.object(record, "process_active", return_value=False):
                        land.check_line(turn)
                    self.assertEqual(gitcall.git_controls(os.environ), incoming)
                    self.assertIn("fix" if red else "land", record.read_state(case.run_dir)["waiting_on"])
                    argv, _, env, *_ = starts.call_args.args
                    self.assertEqual(argv[-2:], ["resume", case.run_dir.name])
                    self.assertEqual(gitcall.git_controls(env), incoming)
                    with patch.dict(os.environ, env, clear=True):
                        if not red:
                            other = config.RUNS / "fix-docs"
                            other.mkdir()
                            record.save_state(other, {
                                "run_id": other.name, "state": "waiting", "repo": str(case.repo),
                                "base": "origin/main", "review": {"verdict": "PASS", "head_sha": "other"},
                                "waiting_on": {"line": turn.name, "joined": 9999999999, "land": "tree"}})
                            handed = []
                            with patch.object(land, "start_line", side_effect=real_start), \
                                    patch.object(record, "process_active",
                                                 side_effect=lambda s: bool(s.get("pid"))), \
                                    patch.object(orch, "start_in_slice",
                                                 side_effect=lambda a, u, e, *x, **k: handed.append((a, e)) or os.getpid()):
                                result = case.review(["PASS"])
                            self.assertTrue(result["merged"], result.get("merge_note"))
                            self.assertTrue(any(a[-2:] == ["resume", other.name] for a, _ in handed))
                            self.assertTrue(any("--lander" in a for a, _ in handed))
                            for _, child in handed:
                                self.assertEqual(gitcall.git_controls(child), incoming)
                        else:
                            seen = []

                            def inspect(lp):
                                seen.append(run.git(lp.wt, "config", "--get", "acme.profile"))
                                raise InterruptedError()

                            case.fix = inspect
                            with self.assertRaises(InterruptedError):
                                case.review(["PASS"])
                            self.assertEqual(seen, ["project"])
                            self.assertEqual(gitcall.git_controls(os.environ), incoming)
                finally:
                    case.doCleanups()

    def _run_pr_cleanup(self, launch_env, *, resume_env=None, project="", clear_controls=False,
                        wait=False, post_fail_once=False):
        case = OwnPr()
        try:
            case.setUp()
            if clear_controls:
                for key in list(gitcall.git_controls(os.environ)):
                    os.environ.pop(key, None)
                (case.root / ".gitconfig").write_text("[acme]\nprofile = default\n")
            else:
                case.git("config", "acme.profile", "default")
            case.git("checkout", "-q", case.heads[0])
            rules = case.repo / "AGENTS.md"
            rules.write_text(rules.read_text().replace(
                "health: none", "health: none\ncleanup: git config --get acme.profile"))
            case.git("commit", "-qam", "Log cleanup profile")
            case.heads[0] = case.git("rev-parse", "HEAD")
            case.hand_push(0)
            if project:
                (config.ENV / "acme.env").write_text(project)
            case.verdicts = ["PASS"]
            seen = []

            def check(cfg, name, body, workspace, *args, **kw):
                seen.append(run.git(workspace, "config", "--get", "acme.profile"))
                return case.reviewer(cfg, name, body, workspace, *args, **kw)

            failed = [post_fail_once]
            real_gh = case.gh

            def flaky_gh(cwd, *args, **kw):
                if failed[0] and args[:1] == ("api",):
                    failed[0] = False
                    return 1, "HTTP 502"
                return real_gh(cwd, *args, **kw)

            for obj, key in ((worker, "kill_marked"), (run, "stop_run_tree"),
                             (run.turns, "stop_run_tree"), (land, "start_line"),
                             (run.history, "Sampler")):
                case.stack.enter_context(patch.object(obj, key))
            for obj, key, value in ((run, "run_slot", nullcontext()), (run, "own_unit", None),
                                    (run.history, "sample_rss", None), (run, "finish", 0)):
                case.stack.enter_context(patch.object(obj, key, return_value=value))
            if wait:
                case.stack.enter_context(patch.object(deliver, "join_line", run.join_line))
            opts = {"--review": None, "--review-pr": URL}
            attempt = lambda: (
                run.review_pr_main(case.cfg, opts, {"--bg": False}, ["--review-pr", URL], case.run_dir),
                record.read_state(case.run_dir))[1]
            with patch.object(worker, "call", side_effect=submitting(check)), \
                    patch.object(gitcall, "gh", side_effect=flaky_gh):
                with patch.dict(os.environ, launch_env):
                    state = attempt()
                first_marker = state.get(gitcall.PR_GIT_FIELD)
                if wait or post_fail_once:
                    self.assertEqual(state["state"], "waiting" if wait else "error")
                    with patch.dict(os.environ, {} if resume_env is None else resume_env):
                        if wait:
                            with patch.object(record, "run_paths", return_value=[str(case.run_dir)]), \
                                    patch.object(record, "process_active", return_value=False):
                                land.check_line(config.RUNS / state["waiting_on"]["line"])
                        state = attempt()
            return (seen, (case.run_dir / "cleanup.log").read_text().splitlines()[1:],
                    (case.run_dir / "run.json").read_text(), state, first_marker)
        finally:
            case.doCleanups()

    def test_pr_cleanup_matches_caller_profile_and_keeps_values_off_disk(self):
        inline = lambda v: dict(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="acme.profile", GIT_CONFIG_VALUE_0=v)
        rich = {**inline("isolated"), "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_1": "acme.internal",
                "GIT_CONFIG_VALUE_1": "private-setting-752d"}
        seen, cleaned, raw, state, _ = self._run_pr_cleanup(rich)
        self.assertTrue(state["merged"])
        self.assertEqual(seen, ["isolated"])
        self.assertEqual(cleaned, ["isolated"])
        self.assertNotIn("private-setting-752d", raw)
        self.assertEqual(len(state[gitcall.PR_GIT_FIELD]), 64)

        for launch, resume, expected in (("isolated", "isolated", ["isolated"]),
                                         ("isolated", None, None), ("default", "other", None)):
            with self.subTest(launch=launch, resume=resume):
                seen, cleaned, raw, state, _ = self._run_pr_cleanup(
                    inline(launch), resume_env=inline(resume) if resume else {}, wait=True)
                self.assertTrue(state["merged"])
                self.assertEqual(seen, [launch])
                if expected is not None:
                    self.assertEqual(cleaned, expected)
                else:
                    self.assertTrue(any("could not run" in line for line in cleaned), cleaned)
                    for value in (launch, resume, "default"):
                        if value:
                            self.assertNotIn(value, "\n".join(cleaned))

        other_cfg = self.root / "separate.gitconfig"
        other_cfg.write_text("[acme]\nprofile = separate\n")
        for label, resume, project, expected in (
                ("inline", inline("other"), "", ["default"]),
                ("file", {"GIT_CONFIG_GLOBAL": str(other_cfg)}, "", ["default"]),
                ("project-only", {**inline("other"), "GIT_CONFIG_GLOBAL": str(other_cfg)},
                 "GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=acme.profile\nGIT_CONFIG_VALUE_0=project\n",
                 ["project"])):
            with self.subTest(empty_controls=label):
                seen, cleaned, _, state, marker = self._run_pr_cleanup(
                    {}, resume_env=resume, project=project, clear_controls=True, wait=True)
                self.assertTrue(state["merged"])
                self.assertEqual(marker, "")
                self.assertEqual(seen, expected)
                self.assertEqual(cleaned, expected)

    def test_pr_cleanup_mixed_project_settings_and_retry_under_changed_caller(self):
        # Caller supplies the indexed pair while only the project supplies GIT_CONFIG_COUNT.
        seen, cleaned, _, state, _ = self._run_pr_cleanup(
            dict(GIT_CONFIG_KEY_0="acme.profile", GIT_CONFIG_VALUE_0="caller"),
            project="GIT_CONFIG_COUNT=1\n")
        self.assertTrue(state["merged"])
        self.assertEqual(seen, ["caller"])
        self.assertEqual(cleaned, ["caller"])

        # Sparse caller index overridden by project retains project precedence on immediate cleanup.
        seen, cleaned, _, state, _ = self._run_pr_cleanup(
            dict(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_1="acme.profile", GIT_CONFIG_VALUE_1="caller"),
            project="GIT_CONFIG_VALUE_1=project\n")
        self.assertTrue(state["merged"])
        self.assertEqual(seen, ["project"])
        self.assertEqual(cleaned, ["project"])

        # Retrying an existing review checkout under a changed caller keeps the original fingerprint.
        inline = lambda v: dict(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="acme.profile", GIT_CONFIG_VALUE_0=v)
        seen, cleaned, _, state, first_marker = self._run_pr_cleanup(
            inline("isolated"), resume_env=inline("other"), post_fail_once=True)
        self.assertTrue(state["merged"])
        self.assertEqual(state[gitcall.PR_GIT_FIELD], first_marker)
        self.assertTrue(any("could not run" in line for line in cleaned), cleaned)
        self.assertNotIn("other", "\n".join(cleaned))


class DeliveryOrigin(OwnPr):
    def setUp(self):
        super().setUp()
        self.remote = Path(shutil.move(self.remote, self.root / "original/acme/widget.git"))
        self.git("remote", "set-url", "origin", str(self.remote))

    def gh_json(self, *args, **kw):
        current, why = super().gh_json(*args, **kw)
        if "head" in current:
            for side in ("base", "head"):
                current[side]["repo"] = dict(node_id="ACME", full_name="acme/widget", clone_url=str(self.remote))
            current.update(number=7, merge_commit_sha="c" * 40, merged=bool(self.merges),
                           state="closed" if self.merges else "open")
        return current, why

    def gh(self, cwd, *args, **kw):
        if "graphql" in args:
            self.events.append("delete")
            return 0, '{"data":{"updateRefs":{"clientMutationId":null}}}'
        if "PATCH" in args:
            self.events.append("patch")
            return 0, ""
        return super().gh(cwd, *args, **kw)

    def review_with(self, caller, project, *, resume=False):
        def inline(key, value):
            return dict(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=key, GIT_CONFIG_VALUE_0=value)

        (config.ENV / "acme.env").write_text("".join(f"{k}={v}\n" for k, v in inline(*project).items()))
        if resume:
            with patch.dict(os.environ), patch.object(gitcall, "gh", return_value=(1, "HTTP 502")):
                self.assertEqual(self.review(["PASS"])["state"], "error")
        with patch.dict(os.environ, inline(*caller)):
            state = self.review(["PASS"])
        self.assertTrue(state["merged"])
        return state

    def test_resumed_delivery_keeps_a_shared_private_rewrite_out_of_the_receipt(self):
        mirror = self.root / "acme-private-mirror.git"
        mirror.symlink_to(self.remote)
        rewrite = f"url.{mirror}.insteadOf", str(self.remote)
        self.review_with(rewrite, rewrite, resume=True)
        self.assertNotIn(str(mirror), (self.run_dir / "run.json").read_text())

    def test_same_branch_and_sha_in_another_origin_cannot_authorize_deletion(self):
        def rewrite(name):
            mirror = self.root / name / "acme/widget.git"
            shutil.copytree(self.remote, mirror)
            return f"url.{mirror}.insteadOf", str(self.remote)

        state = self.review_with(rewrite("caller"), rewrite("project"))
        self.assertIsNone(state["delivery_origin"])
        self.assertIsNone(state.get("delivery_source"))
        self.assertNotIn("delete", self.events)
        self.assertNotIn("patch", self.events)

    def test_unrelated_git_settings_keep_the_confirmed_source(self):
        state = self.review_with(("acme.profile", "caller"), ("acme.profile", "project"))
        self.assertEqual(state["delivery_origin"], str(self.remote))
        self.assertTrue(state["delivery_source"])
        self.assertEqual(self.events.count("delete"), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
