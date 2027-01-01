"""A parked run consumes its lander's verdict, lands itself, or repairs and rejoins.

Offline: local Git, invented GitHub replies and workers, and an isolated HOME.
"""

from contextlib import nullcontext, redirect_stdout
import copy
import fcntl
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, deliver, gate, gc, gitcall, handback, history, land, notify, record, roundloop, run, transitions, turns, usage, watch, worker
from fixtures.hand_in import submitting
from test_merge_step import conflict, make_loop, make_repos, resolve
from fixtures.sandbox import Sandbox

URL = "https://github.com/acme/widget/pull/7"
SUITE = "test ! -f broken.txt"


class LanderWakes(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(land, "start_line"))
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AGENTKIT_SESSION": "",
            "AGENTKIT_RUN_DIR": "", "AK_RUN_ROLE": "", "AGENTKIT_DISCORD_WEBHOOK": "off",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        self.remote, self.owner, self.wt = make_repos(self.root)
        (self.owner / "AGENTS.md").write_text(f"---\ntests: {SUITE}\n---\n")
        self.commit(self.owner, "declare suite")
        run.git(self.owner, "push", "origin", "main")
        run.git(self.wt, "fetch", "origin")
        run.git(self.wt, "rebase", "origin/main")
        self.lp, self.directory, _ = make_loop(config.RUNS, self.wt, spent=3)
        self.lp.state["run_id"] = self.directory.name
        (self.directory / "task.md").write_text(
            f"---\nrepo: {self.wt}\n---\n# Land work\n\n## Done when\n```bash\ntrue\n```\n")
        self.turn = deliver.turn_path(self.lp, "origin/main")
        self.events, self.commands, self.merges = [], [], []
        self.verdicts = iter(["PASS"])
        self.fix = True
        self.check_result = (True, "")
        self.real_checks = run.checks
        self.fixer_inputs = []
        self.stack.enter_context(patch.object(record, "process_active", return_value=False))
        self.wake = self.stack.enter_context(patch.object(watch, "launch_resume", return_value=os.getpid()))
        self.stack.enter_context(patch.object(roundloop, "execute", side_effect=self.fixer))
        self.stack.enter_context(patch.object(turns, "call_retrying", side_effect=submitting(self.reviewer)))
        self.stack.enter_context(patch.object(deliver, "rights", return_value=("acme/widget", "WRITE")))
        self.stack.enter_context(patch.object(deliver, "checks", side_effect=lambda *a: self.check_result))
        self.stack.enter_context(patch.object(gitcall, "gh", side_effect=self.gh))
        self.stack.enter_context(patch.object(run.box, "check"))
        self.stack.enter_context(patch.object(handback, "launcher_world", return_value=nullcontext(True)))
        self.stack.enter_context(patch.object(run, "place_here", return_value=None))
        stop = self.stack.enter_context(patch.object(run, "stop_run_tree"))
        self.stack.enter_context(patch.object(turns, "stop_run_tree", stop))
        self.stack.enter_context(patch.object(handback, "hand_back", return_value=True))
        self.stack.enter_context(patch.object(notify, "shaped", side_effect=AssertionError("notification")))
        self.stack.enter_context(patch.object(run.history, "Sampler"))
        self.stack.enter_context(patch.object(run.history, "sample_rss", return_value=None))
        self.stack.enter_context(patch.object(usage, "collect", return_value={}))
        self.stack.enter_context(patch.object(usage, "pick_order", return_value=["opus", "astra"]))
        self.stack.enter_context(patch.object(gc, "disk_pressure", return_value=False))
        real_check = gate.run_done_when

        def checks(cmds, cwd, *args, **kw):
            self.commands.append(list(cmds))
            if Path(cwd) == self.wt:
                self.assert_free()
                self.assertNotIn(SUITE, cmds, "only the lander repeats the suite")
            return real_check(cmds, cwd, *args, **kw)

        self.stack.enter_context(patch.object(gate, "run_done_when", side_effect=checks))

    def commit(self, cwd, message):
        run.git(cwd, "add", "-A")
        run.git(cwd, "commit", "-m", message)

    def assert_free(self, free=True):
        with self.turn.open("a") as probe:
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.assertFalse(free, "fixing or reviewing while holding the merge lock")
            else:
                self.assertTrue(free, "delivery did not hold the merge lock")

    def gh(self, cwd, *args, **_kw):
        self.assert_free(False)
        if args[:2] == ("pr", "create"):
            return 0, URL
        if args[:5] == ("api", "--hostname", "github.com", "-X", "PATCH"):
            return 0, ""
        if args[:4] == ("api", "--hostname", "github.com", "graphql"):
            return 0, json.dumps("Reviewed work\n\nCo-authored-by: Fixture <fixture@localhost>")
        if args[:2] == ("pr", "merge"):
            self.merges.append(args)
            return 0, "merged"
        if args == ("api", "--hostname", "github.com", "repos/acme/widget/pulls/7"):    # the read for a revert line: no merge needs it
            return 1, "gh: Not Found (HTTP 404)"
        raise AssertionError(args)

    def fixer(self, lp, role, text, name, **_kw):
        self.assert_free()
        self.fixer_inputs.append(text)
        self.events.append((name, lp.rnd))
        self.assertEqual(role, "fixer")
        if name == "rebase-fixer":
            return resolve(self.wt)
        if name == "merge-fixer":
            (self.wt / "shared").write_text("both intents\n")
            run.git(self.wt, "add", "shared")
            run.git(self.wt, "commit", "--no-edit")
        elif self.fix:
            if (self.wt / "broken.txt").exists():
                (self.wt / "broken.txt").unlink()
            else:
                (self.wt / "fixed.txt").write_text("fixed\n")
            self.commit(self.wt, "fix landing check")
        if name == "final-fixer":
            self.assertIn("Fix the root cause", text)
        return "## Summary\nFixed landing."

    def reviewer(self, cfg, name, body, workspace, out, role, session, log, limit=None, **_kw):
        self.assert_free()
        self.events.append(("reviewer", out.parent.name))
        verdict = next(self.verdicts)
        if isinstance(verdict, Exception):
            raise verdict
        finding = "- work.txt:1 - the repair drops intent\n" if verdict == "FAIL" else "- none\n"
        answer = f"VERDICT: {verdict}\n\n## Findings\n{finding}"
        out.mkdir(parents=True)
        (out / "final.md").write_text(answer)
        return 0, answer, session, False

    def park(self, method="squash", spent=3, broken=False):
        if broken:
            (self.wt / "broken.txt").write_text("broken\n")
            self.commit(self.wt, "broken work")
        identity = run.commit_identity(self.wt)
        self.lp.state["review"].update(identity)
        self.lp.state["round_summaries"] = self.lp.state["round_summaries"][:spent]
        (self.directory / f"round-{spent}").mkdir(parents=True, exist_ok=True)
        self.lp.state.update(state="waiting", merge_method=method,
                             waiting_on={"line": self.turn.name, "joined": 10})
        self.lp.save()
        history.start_run(self.directory.name, started_at=1)
        self.history = copy.deepcopy(self.lp.state["round_summaries"])
        land.check_line(self.turn)
        self.wake.assert_called_once()
        return record.read_state(self.directory)["waiting_on"]

    def assert_rounds(self, state):
        self.assertEqual(state["round_summaries"], self.history)
        self.assertEqual(state["rounds"], 3)

    def assert_green(self, method):
        (self.owner / "tip.txt").write_text("target moved\n")
        self.commit(self.owner, "move target")
        run.git(self.owner, "push", "origin", "main")
        old_head = run.git(self.wt, "rev-parse", "HEAD")
        wait = self.park(method)
        self.assertIn("land", wait)
        commands = copy.deepcopy(self.commands)
        with patch.object(run, "finish", wraps=run.finish) as finish:
            self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        finish.assert_called_once()
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "pass")
        self.assertTrue(state["merged"])
        self.assertNotIn("waiting_on", state)
        self.assertEqual(state["final_check"]["tree_sha"], wait["land"])
        self.assertEqual(self.commands, commands)
        self.assertEqual(self.events, [])
        self.assert_rounds(state)
        self.assertEqual(len(self.merges), 1)
        args = self.merges[0]
        self.assertIn(f"--{method}", args)
        trailer = f"Suite-Passed-Tree: {wait['land']}"
        if method == "rebase":
            self.assertIn(trailer, run.git(self.wt, "show", "-s", "--format=%B", "HEAD"))
        else:
            self.assertIn(trailer, args[args.index("--body") + 1])
        if method == "merge":
            self.assertTrue(roundloop.integrated(self.wt, old_head))
            self.assertEqual(len(run.git(self.wt, "show", "-s", "--format=%P", "HEAD").split()), 2)
        self.assert_free()

    def test_green_squash_lands_and_finishes(self):
        self.assert_green("squash")

    def test_green_rebase_keeps_the_suite_trailer(self):
        self.assert_green("rebase")

    def test_green_merge_integrates_without_flattening_or_skipping(self):
        self.assert_green("merge")

    def test_changed_tree_rejoins_at_the_same_place(self):
        wait = self.park()
        (self.owner / "other.txt").write_text("external move\n")
        self.commit(self.owner, "another target move")
        run.git(self.owner, "push", "origin", "main")
        commands = copy.deepcopy(self.commands)
        log = self.directory / "log.txt"
        with log.open("a") as output:
            output.write("MARKER\n")
        with patch.object(sys, "argv", [str(REPO / "bin" / "ak"), "run", "resume", self.directory.name]), \
                patch.object(run, "spawn_bg", side_effect=AssertionError("second worker")), \
                patch.object(run, "follow_run", side_effect=AssertionError("follower")), \
                log.open("a") as output, redirect_stdout(output):
            self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "waiting")
        self.assertIsNone(state["pid"])
        self.assertEqual(log.read_text().count("MARKER"), 1)
        self.assertEqual(state["waiting_on"], {"line": self.turn.name, "joined": wait["joined"]})
        # it says why, with both trees: the one it has on the tip and the one the lander passed
        self.assertIn(wait["land"][:12], state["error"])
        self.assertIn(state["review"]["tree_sha"][:12], state["error"])
        self.assertIn("rejoins the line: ", log.read_text())
        self.assertEqual(self.commands, commands)
        self.assertEqual(self.events, [])
        self.assertEqual(self.merges, [])
        self.assert_rounds(state)
        land.check_line(self.turn)
        self.assertEqual(run.cmd_resume([self.directory.name]), 0)

    def test_a_conflict_on_the_tip_rejoins_at_the_same_place_and_says_so(self):
        wait = self.park()
        (self.owner / "work.txt").write_text("the target's own work\n")
        self.commit(self.owner, "a conflicting target move")
        run.git(self.owner, "push", "origin", "main")
        log = self.directory / "log.txt"
        with patch.object(sys, "argv", [str(REPO / "bin" / "ak"), "run", "resume", self.directory.name]), \
                patch.object(run, "spawn_bg", side_effect=AssertionError("second worker")), \
                patch.object(run, "follow_run", side_effect=AssertionError("follower")), \
                log.open("a") as output, redirect_stdout(output):
            self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["waiting_on"], {"line": self.turn.name, "joined": wait["joined"]})
        self.assertIn("stopped on a conflict", state["error"])
        self.assertIn("rejoins the line: ", log.read_text())
        self.assertEqual(self.merges, [])

    def test_foreground_follow_keeps_a_landing_fixers_quota_or_login_failure(self):
        self.park(broken=True)
        parked = record.read_state(self.directory)
        for failure, word in ((run.Exhausted("provider spent during the landing fixer"), "exhausted"),
                              (worker.LoginExpired("claude", "sign in again"), "waiting_login")):
            with self.subTest(state=word):
                record.save_state(self.directory, copy.deepcopy(parked))
                with patch.object(roundloop, "execute", side_effect=failure), redirect_stdout(io.StringIO()):
                    result = run.cmd_resume([self.directory.name])
                saved = record.read_state(self.directory)
                self.assertEqual((result, saved["state"]), (1, word))
                self.assertTrue(run.review_pass(saved, self.lp.cfg))
                with patch.object(run.jobs, "job_await", return_value=saved), redirect_stdout(io.StringIO()):
                    self.assertEqual(run.follow_run(self.directory, self.lp.cfg), result)

    def test_red_repairs_outside_the_lock_and_keeps_its_place(self):
        wait = self.park(broken=True)
        self.assertIn("fix", wait)
        other = config.RUNS / "other"
        other.mkdir()
        original = {**record.read_state(self.directory), "run_id": other.name,
                    "waiting_on": {"line": self.turn.name, "joined": 20}}
        record.save_state(other, original)
        self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["waiting_on"]["joined"], wait["joined"])
        self.assertNotIn("fix", state["waiting_on"])
        self.assertNotIn("land", state["waiting_on"])
        self.assertEqual(self.events, [("final-fixer", 3), ("reviewer", "round-3")])
        self.assertEqual((state["landing_reds"], state["landing_red"]), (1, wait["fix"]["line"]))
        # Its red stays unjudged while the run has not merged.
        self.assertEqual(history.get(self.directory.name)["landing_breaks"], 0)
        self.assertEqual([directory.name for directory, _ in land.line(self.turn)], ["run", "other"])
        self.assertEqual(record.read_state(other), original)
        self.assert_rounds(state)
        self.assertEqual(self.merges, [])

    def test_failed_re_review_without_a_round_left_ends_with_findings(self):
        self.verdicts = iter(["FAIL"])
        self.lp.state["policy"] = {**config.policy(), "extra_rounds": 0}    # the one finding buys none
        self.park(broken=True)
        self.assertEqual(run.cmd_resume([self.directory.name]), 1)
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "fail")
        self.assertEqual(state["review"]["verdict"], "FAIL")
        self.assertIn("the repair drops intent", state["findings"])
        self.assertNotIn("waiting_on", state)
        self.assertEqual(self.events, [("final-fixer", 3), ("reviewer", "round-3")])
        self.assert_rounds(state)

    def test_a_repair_rejected_as_another_attempt_spent_the_last_review_names_the_check(self):
        self.verdicts = iter(["FAIL"])
        red = self.park(spent=2, broken=True)["fix"]["line"]
        self.ended("again", state="fail", verdict="FAIL", change="run", round_summaries=self.history[:1])
        self.assertEqual(run.cmd_resume([self.directory.name]), 1)
        self.assertEqual(record.read_state(self.directory)["state"], "blocked")
        self.assertIn(f"\nfinal check: failed at landing: {red}\n", (self.directory / "result.md").read_text())

    def test_a_repair_that_passed_the_line_leaves_no_red_check_in_the_result(self):
        self.park(broken=True)
        self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        repaired = record.read_state(self.directory)
        for lost in ("landing_red", "landing_reds", None):      # an older ak's, one past its fourth red, and both
            record.save_state(self.directory, {key: value for key, value in repaired.items() if key != lost})
            land.check_line(self.turn)
            state = record.read_state(self.directory)
            self.assertIn("land", state["waiting_on"])
            self.assertEqual(state.get("landing_reds"), None if lost == "landing_reds" else 1)
            for ended in ("waiting", "fail"):       # from the pass on, whatever the delivery comes to
                self.assertEqual(handback.final_check_line({**state, "state": ended}, [SUITE + "  # once"]),
                                 "final check: not run", lost)
        run.git(self.wt, "push", "origin", "HEAD:main")     # its tree lands before its own delivery
        run.cmd_resume([self.directory.name])
        self.assertTrue(record.read_state(self.directory)["on_target"])
        self.assertIn("\nfinal check: not run\n", (self.directory / "result.md").read_text())

    def test_required_pr_check_failure_is_red(self):
        self.check_result = (False, "required checks failed: unit")
        self.park()
        self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        # Parked on the fix: its fixer waits for a fix's admission, on the lander's wake.
        self.assertIn("fix", record.read_state(self.directory)["waiting_on"])
        self.assertEqual(self.events, [])
        land.check_line(self.turn)
        self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["pr"], URL)
        self.assertEqual(state["landing_reds"], 1)
        self.assertEqual(history.get(self.directory.name)["landing_breaks"], 0)
        self.assertIn("required checks failed: unit", (self.directory / "pr-checks.log").read_text())
        self.assertEqual(self.events, [("final-fixer", 3), ("reviewer", "round-3")])
        self.assertEqual(self.merges, [])
        self.assert_rounds(state)

    def test_a_rejected_repair_names_the_last_red_check_beside_the_suites_pass(self):
        self.verdicts = iter(["PASS", "FAIL"])
        self.lp.state["policy"] = {**config.policy(), "extra_rounds": 0}
        self.check_result = (False, "required checks failed: unit")
        self.park(broken=True)
        self.assertEqual(run.cmd_resume([self.directory.name]), 0)      # the suite's red, repaired
        land.check_line(self.turn)
        self.assertEqual(run.cmd_resume([self.directory.name]), 0)      # the suite passes, `unit` is red
        state = record.read_state(self.directory)
        self.assertIsNone(state["landing_red"])
        land.check_line(self.turn)
        self.assertEqual(run.cmd_resume([self.directory.name]), 1)
        self.assertIn(f"\nfinal check: passed at landing on {state['final_check']['sha']}; "
                      "failed at landing: required checks failed: unit\n",
                      (self.directory / "result.md").read_text())

    def test_required_check_output_reaches_the_fixer(self):
        self.park()
        classic = {"data": {"repository": {"ref": {"branchProtectionRule": None}}}}
        output = "FAIL work.txt: expected both intents"
        replies = iter([
            [[{"type": "required_status_checks", "parameters": {"required_status_checks": [
                {"context": "unit", "integration_id": 7}]}}]],
            classic,
            [{"check_runs": [{"id": 1, "name": "unit", "app": {"id": 7},
                "status": "completed", "conclusion": "failure", "output": {"text": output}}]}]])
        with patch.object(deliver, "checks", side_effect=self.real_checks), \
                patch.object(deliver, "gh_json", side_effect=lambda *a, **kw: (next(replies), "")):
            self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        land.check_line(self.turn)
        self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        self.assertIn(output, self.fixer_inputs[0])
        self.assertIn(output, (self.directory / "pr-checks.log").read_text())
        self.assert_rounds(record.read_state(self.directory))

    def test_target_moving_during_pr_checks_keeps_the_place_and_needs_another_verdict(self):
        wait = self.park()
        commands = copy.deepcopy(self.commands)

        def checks(lp, url):
            self.assert_free(False)
            (self.owner / "other.txt").write_text("external move\n")
            self.commit(self.owner, "move during checks")
            run.git(self.owner, "push", "origin", "main")
            return True, ""

        with patch.object(deliver, "checks", side_effect=checks):
            self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["waiting_on"], {"line": self.turn.name, "joined": wait["joined"]})
        self.assertEqual(self.events, [])
        self.assertEqual(self.merges, [])
        self.assertEqual(self.commands, commands)
        self.assert_rounds(state)

    def test_fourth_red_hands_back_its_last_failure_without_a_fourth_fixer(self):
        self.fix = False
        self.verdicts = iter(["PASS"] * 3)
        self.park(broken=True)
        for red in range(1, 5):
            last_log = record.read_state(self.directory)["waiting_on"]["fix"]["log"]
            with patch.object(run.time, "time", return_value=10000 + red):
                self.assertEqual(run.cmd_resume([self.directory.name]), 0 if red < 4 else 1)
            state = record.read_state(self.directory)
            # The ending spends the count: a resume of the failed run counts its reds afresh.
            self.assertEqual(state.get("landing_reds"), red if red < 4 else None)
            self.assert_rounds(state)
            if red < 4:
                self.assertEqual(state["state"], "waiting")
                land.check_line(self.turn)
        self.assertNotEqual(state["state"], "waiting")
        self.assertTrue(state["merge_failed"])
        self.assertIn("landing failed four times", state["merge_note"])
        self.assertIn(SUITE, state["merge_note"])
        self.assertIn(last_log, state["merge_note"])
        self.assertIn(f"\nfinal check: failed at landing: {state['landing_red']}\n",
                      (self.directory / "result.md").read_text())
        self.assertEqual(len(self.events), 6)

    def assert_conflict(self, method):
        conflict(self.owner, self.wt)
        wait = self.park(method)
        self.assertIn("fix", wait)
        self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "waiting")
        how = "merge" if method == "merge" else "rebase"
        self.assertEqual(self.events, [(f"{how}-fixer", 3), ("reviewer", "round-3")])
        self.assert_rounds(state)
        # a conflict with the target says nothing about what review let through
        self.assertFalse(history.get(self.directory.name)["landing_breaks"])
        self.assertFalse(gitcall.in_progress(self.wt, how))
        self.assertTrue(roundloop.integrated(self.wt, "origin/main"))

    def test_conflict_uses_the_existing_rebase_fixer(self):
        self.assert_conflict("squash")

    def test_merge_conflict_uses_the_existing_merge_fixer(self):
        self.assert_conflict("merge")

    def assert_suite_red_with_unrelated_conflict(self, method):
        (self.wt / "shared").write_text("branch intent\n")
        self.commit(self.wt, "branch shared")
        wait = self.park(method, broken=True)
        failure = Path(wait["fix"]["log"]).read_text()
        self.assertIn(SUITE, failure)
        (self.owner / "shared").write_text("target intent\n")
        self.commit(self.owner, "target shared")
        run.git(self.owner, "push", "origin", "main")

        def fixer(lp, role, text, name, **kw):
            summary = self.fixer(lp, role, text, name, **kw)
            if failure in text and (self.wt / "broken.txt").exists():
                (self.wt / "broken.txt").unlink()
                self.commit(self.wt, "fix the recorded suite failure")
            return summary

        with patch.object(roundloop, "execute", side_effect=fixer):
            self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["landing_reds"], 1)
        self.assertEqual(state["waiting_on"]["joined"], wait["joined"])
        self.assertIn(failure, self.fixer_inputs[0])
        self.assertFalse((self.wt / "broken.txt").exists())
        how = "merge" if method == "merge" else "rebase"
        self.assertEqual(self.events, [(f"{how}-fixer", 3), ("reviewer", "round-3")])
        self.assert_rounds(state)

    def test_suite_red_reaches_an_unrelated_rebase_conflict_fixer(self):
        self.assert_suite_red_with_unrelated_conflict("squash")

    def test_suite_red_reaches_an_unrelated_merge_conflict_fixer(self):
        self.assert_suite_red_with_unrelated_conflict("merge")

    def test_interrupted_clean_integration_still_repairs_the_recorded_red(self):
        self.verdicts = iter(["PASS", "PASS"])
        (self.owner / "other.txt").write_text("target moved\n")
        self.commit(self.owner, "move target")
        run.git(self.owner, "push", "origin", "main")
        self.assertIn("fix", self.park(broken=True))
        checks = gate.run_done_when
        calls = []

        def stopped_once(cmds, cwd, *args, **kw):
            if Path(cwd) == self.wt and not calls:
                calls.append(cwd)
                raise run.Exhausted("stopped during the done-when after the rebase")
            return checks(cmds, cwd, *args, **kw)

        with patch.object(gate, "run_done_when", side_effect=stopped_once):
            self.assertEqual(run.cmd_resume([self.directory.name]), 1)
        self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["landing_reds"], 1)
        self.assertEqual(self.events, [("reviewer", "round-3"), ("final-fixer", 3),
                                       ("reviewer", "round-3")])
        self.assertFalse((self.wt / "broken.txt").exists())
        self.assert_rounds(state)

    def test_interrupted_re_review_keeps_its_red_count_and_task_round(self):
        self.verdicts = iter([run.Exhausted("review interrupted"), "PASS"])
        self.park(broken=True)

        def fixer(lp, role, text, name, **kw):
            self.fixer(lp, role, text, name, **kw)
            return ""

        with patch.object(roundloop, "execute", side_effect=fixer):
            self.assertEqual(run.cmd_resume([self.directory.name]), 1)
            saved = record.read_state(self.directory)
            self.assertEqual(saved["state"], "exhausted")
            self.assertEqual(saved["landing_reds"], 1)
            self.assertIs(saved["review_pending"]["record"], False)
            self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        state = record.read_state(self.directory)
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["landing_reds"], 1)
        self.assertEqual(sum(name == "final-fixer" for name, _ in self.events), 1)
        self.assert_rounds(state)

    def test_target_waiter_tick_leaves_line_members_to_the_lander(self):
        self.park()
        state = record.read_state(self.directory)
        with patch.object(transitions, "upstream_sha", side_effect=AssertionError("target probe")):
            watch.resume_waiting(run=self.directory)
        self.assertEqual(record.read_state(self.directory), state)

    def assert_abandoned_integration_gets_remaining_rounds(self, stuck):
        self.verdicts = iter(["FAIL", "PASS"])
        red = [stuck == "checks"]
        if stuck == "rebase":
            conflict(self.owner, self.wt)
            wait = self.park(spent=1)
        else:
            wait = self.park(spent=1, broken=True)
            (self.owner / "tip.txt").write_text("moved\n")
            self.commit(self.owner, "move target")
            run.git(self.owner, "push", "origin", "main")
        real = gate.run_done_when

        def checks(cmds, cwd, out, *args, **kw):
            if red[0] and Path(cwd) == self.wt:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text("$ true\n[exit 1]\nFAIL still red\n")
                return False, "$ true\n[exit 1]\nFAIL still red\n"
            return real(cmds, cwd, out, *args, **kw)

        def fixer(lp, role, text, name, **_kw):
            lp.state.update(verdict=None, review=None)
            lp.round_dir.mkdir(parents=True, exist_ok=True)
            self.fixer_inputs.append((name, text))
            self.events.append((name, lp.rnd))
            if name == "executor":
                red[0] = False
                (self.wt / "work.txt").write_text("fixed\n")
                self.commit(self.wt, "fix the finding")
            elif name == "rebase-fixer" and lp.rnd > 1:
                return resolve(self.wt)
            elif name == "rerun-fixer":
                (self.wt / "try.txt").write_text(f"{len(self.events)}\n")
                self.commit(self.wt, "try")
            return "## Summary\nTried."

        with patch.object(roundloop, "execute", side_effect=fixer), \
                patch.object(gate, "run_done_when", side_effect=checks), \
                patch.object(roundloop, "how_to_integrate",
                             wraps=roundloop.how_to_integrate) as how:
            self.assertEqual(run.cmd_resume([self.directory.name]), 0)
        self.assertEqual(how.call_count, 1 if stuck == "checks" else 2)
        state = record.read_state(self.directory)
        self.assertEqual((state["state"], state["verdict"]), ("waiting", "PASS"))
        self.assertEqual(state["waiting_on"]["joined"], wait["joined"])
        self.assertNotIn("fix", state["waiting_on"])
        self.assertEqual([entry["round"] for entry in state["round_summaries"]], [1, 2])
        executor_prompts = [text for name, text in self.fixer_inputs if name == "executor"]
        self.assertEqual(len(executor_prompts), 1)
        self.assertIn("the repair drops intent", executor_prompts[0])
        expected = ([("rerun-fixer", 1)] * 3 + [("reviewer", "round-1"), ("executor", 2),
                                                ("reviewer", "round-2")]
                    if stuck == "checks"
                    else [("rebase-fixer", 1)] * 3 + [("reviewer", "round-1"), ("executor", 2),
                                                      ("rebase-fixer", 2), ("reviewer", "round-2")])
        self.assertEqual(self.events, expected)

    def test_failed_review_after_abandoned_checks_gets_remaining_rounds(self):
        self.assert_abandoned_integration_gets_remaining_rounds("checks")

    def test_failed_review_after_abandoned_rebase_gets_remaining_rounds(self):
        self.assert_abandoned_integration_gets_remaining_rounds("rebase")

    def test_failed_review_after_abandoned_integration_without_rounds_ends_fail(self):
        self.verdicts = iter(["FAIL"])
        self.lp.state["policy"] = {**config.policy(), "extra_rounds": 0}
        self.park(spent=3, broken=True)
        (self.owner / "tip.txt").write_text("moved\n")
        self.commit(self.owner, "move target")
        run.git(self.owner, "push", "origin", "main")
        real = gate.run_done_when

        def checks(cmds, cwd, out, *args, **kw):
            if Path(cwd) == self.wt:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text("$ true\n[exit 1]\nFAIL still red\n")
                return False, "$ true\n[exit 1]\nFAIL still red\n"
            return real(cmds, cwd, out, *args, **kw)

        def fixer(lp, role, text, name, **_kw):
            self.events.append((name, lp.rnd))
            (self.wt / "try.txt").write_text(f"{len(self.events)}\n")
            self.commit(self.wt, "try")
            return "## Summary\nTried."

        with patch.object(roundloop, "execute", side_effect=fixer), \
                patch.object(gate, "run_done_when", side_effect=checks):
            self.assertEqual(run.cmd_resume([self.directory.name]), 1)
        state = record.read_state(self.directory)
        self.assertEqual((state["state"], state["verdict"]), ("fail", "FAIL"))
        self.assertNotIn("waiting_on", state)
        self.assertIn("the repair drops intent", state["findings"])
        self.assertEqual(state["merge_note"],
                         "done-when or review after the rebase of origin/main did not pass")
        self.assertEqual(self.events, [("rerun-fixer", 3)] * 3 + [("reviewer", "round-3")])
        self.assert_rounds(state)

    def test_failed_review_after_abandoned_integration_with_review_off_ends_fail(self):
        state = self.lp.state
        state.update(rounds=0, policy={**config.policy(), "review_rounds": 0}, reviewer=None,
                     round_summaries=[], verdict=None, review=None)
        record.save_state(self.directory, state)
        self.lp = run.Loop(self.lp.cfg, self.directory, state, {}, self.lp.log, self.wt,
                           "body", ["true"], "context")

        def attempt(lp, role, text, name, **_kw):
            self.events.append((name, lp.rnd))
            lp.state.update(verdict=None, review=None)
            lp.round_dir.mkdir(parents=True, exist_ok=True)
            (self.wt / ("broken.txt" if role == "executor" else "try.txt")).write_text(
                f"{len(self.events)}\n")
            self.commit(self.wt, "work")
            return "## Summary\nTried."

        def check(*_args, **_kw):
            if (self.wt / "tip.txt").exists():
                return False, "$ check\n[exit 1]\nFAIL still red\n"
            return True, "$ check\n[exit 0]\n"

        with patch.object(roundloop, "execute", side_effect=attempt), \
                patch.object(gate, "run_round", side_effect=check):
            run.rounds(self.lp)
            self.assertIn("fix", self.park(spent=0))
            (self.owner / "tip.txt").write_text("moved\n")
            self.commit(self.owner, "move target")
            run.git(self.owner, "push", "origin", "main")
            self.assertEqual(run.cmd_resume([self.directory.name]), 1)
        saved = record.read_state(self.directory)
        self.assertEqual((saved["state"], saved["verdict"]), ("fail", "FAIL"))
        self.assertNotIn("waiting_on", saved)
        self.assertIn("FAIL still red", saved["error"])
        self.assertEqual(self.events, [("executor", 1)] + [("rerun-fixer", 0)] * 3)

    def test_fixer_round_after_abandoned_integration_clears_stale_waiting_error(self):
        self.verdicts = iter(["FAIL", "FAIL"])
        self.lp.state["policy"] = {**config.policy(), "extra_rounds": 0}
        self.park(spent=2, broken=True)
        (self.owner / "tip.txt").write_text("moved\n")
        self.commit(self.owner, "move target")
        run.git(self.owner, "push", "origin", "main")
        red = [True]
        real = gate.run_done_when

        def checks(cmds, cwd, out, *args, **kw):
            if red[0] and Path(cwd) == self.wt:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text("$ true\n[exit 1]\nFAIL still red\n")
                return False, "$ true\n[exit 1]\nFAIL still red\n"
            return real(cmds, cwd, out, *args, **kw)

        def fixer(lp, role, text, name, **_kw):
            lp.state.update(verdict=None, review=None)
            lp.round_dir.mkdir(parents=True, exist_ok=True)
            self.events.append((name, lp.rnd))
            if name == "executor":
                red[0] = False
                (self.wt / "work.txt").write_text("still has review finding\n")
            else:
                (self.wt / "try.txt").write_text(f"{len(self.events)}\n")
            self.commit(self.wt, "try")
            return "## Summary\nTried."

        with patch.object(roundloop, "execute", side_effect=fixer), \
                patch.object(gate, "run_done_when", side_effect=checks):
            self.assertEqual(run.cmd_resume([self.directory.name]), 1)
        state = record.read_state(self.directory)
        self.assertEqual((state["state"], state["verdict"]), ("fail", "FAIL"))
        self.assertIsNone(state["error"])
        self.assertTrue(state["review"]["done_when"])
        report = (self.directory / "result.md").read_text()
        self.assertNotIn("FAIL still red", report)
        self.assertIn("the repair drops intent", report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
