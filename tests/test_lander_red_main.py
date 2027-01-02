"""A red target gets one repair once the retry ladder is climbed; the other line members
keep their places and no blame.

Offline: local Git and real suites, with isolated state and fake repair launches and wakes.
"""

from contextlib import ExitStack
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import rerun_on_tmpfs
import test_lander as fixture
from agentkit import (config, deliver, gate, gitcall, handback, history, land, record,
                      roundloop, run, transitions, watch)

SUITE = "test ! -f broken.txt"


class RedMain(unittest.TestCase):
    commit = fixture.Lander.commit
    advance = fixture.Lander.advance
    check = fixture.Lander.check
    wait = fixture.Lander.wait
    assert_cleaned = fixture.Lander.assert_cleaned

    def setUp(self):
        fixture.LanderFixture.setUp(self)
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {SUITE}\n---\n")
        self.commit("declare target suite")
        run.git(self.repo, "push", "origin", "main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        self.prepared = []
        self.stack.enter_context(patch.object(run, "prepare", side_effect=self.prepare))
        self.spawn = self.stack.enter_context(patch.object(run, "spawn_bg", return_value=0))
        self.stack.enter_context(patch.object(watch, "seat_closed", return_value=False))
        config.session_path("seat").write_text("{}")

    def prepare(self, directory, opts, log, cfg, receipt=None, **_kw):
        self.prepared.append((directory, opts))
        record.save_state(directory, {**receipt, "run_id": directory.name,
                                      "state": "queued", "slot_waiting": True,
                                      "first": bool(opts.get("--first"))})

    def member(self, name="first", joined=1, **files):
        directory = fixture.Lander.member(self, name, joined, once="true", **files)
        with record.record(directory) as state:
            state["launched_session"] = "seat"
        return directory

    def red_line(self):
        first = self.member()
        later = self.member("later", joined=2)
        self.advance(**{"broken.txt": "target breakage\n"})
        before = {directory: (directory / "run.json").read_bytes()
                  for directory in (first, later)}
        land.check_line(self.turn)
        return first, later, before

    def exhaust(self):
        fixture.climb_ladder(self.turn)

    def assert_parked(self, before):
        for directory, original in before.items():
            self.assertEqual((directory / "run.json").read_bytes(), original)

    def ready_repair(self, directory):
        tip = run.git(self.repo, "rev-parse", "origin/main")
        branch = f"ak/{directory.name}"
        run.git(self.repo, "checkout", "-b", branch, tip)
        run.git(self.repo, "rm", "broken.txt")
        (self.repo / "work.txt").write_text("work\n")
        self.commit("repair target")
        identity = run.commit_identity(self.repo)
        run.git(self.repo, "checkout", "main")
        with record.record(directory) as state:
            state.update(state="waiting", worktree=str(self.repo), branch=branch,
                         base="origin/main", target="main", base_sha=tip,
                         merge_method="squash", review={"verdict": "PASS", **identity},
                         waiting_on={"line": self.turn.name, "joined": 100},
                         finished_at=time.time())
        return branch

    def test_red_through_the_ladder_gets_one_repair_and_leaves_every_member_unblamed(self):
        first, _, before = self.red_line()
        self.assert_parked(before)
        self.wake.assert_not_called()
        self.assertEqual(len(self.checks), 2)
        self.assertEqual(self.checks[1][0], [SUITE])
        self.assertEqual(self.prepared, [])
        with patch.object(land, "_blame_tip") as walk:
            self.exhaust()
        walk.assert_not_called()    # its red named no test: no earlier commit is checked
        self.assertEqual(len(self.checks), 3)
        self.assertEqual(self.checks[2][0], [SUITE])
        self.assertEqual(len(self.prepared), 1)
        directory, opts = self.prepared[0]
        self.assertTrue(opts["--first"])
        repair = record.read_state(directory)
        self.assertEqual(repair["repair"], {"target": "main", "command": SUITE})
        self.assertEqual(repair["repair_tip"], run.git(self.repo, "rev-parse", "origin/main"))
        self.assertIn("target's own tip", (directory / "task.md").read_text())
        for _ in range(3):
            land.check_line(self.turn)
        self.assertEqual(len(self.prepared), 1)
        self.assertEqual(len(self.checks), 3)
        self.assert_parked(before)
        self.wake.assert_not_called()
        self.assertIn("Tree: ", (first / "target-probe.log").read_text())
        self.assert_cleaned()

    def test_a_target_another_landers_code_passed_is_checked_again_before_any_blame(self):
        # An ak change can break the checks themselves: main's pass from before it counts not.
        first = self.member()
        self.advance(**{"broken.txt": "target breakage\n"})
        tree = run.git(self.repo, "rev-parse", "main^{tree}")
        land.note(self.turn, [tree], "earlier", checks=[SUITE])
        path = land._trees(self.turn)[0]
        kept = json.loads(path.read_text())
        kept["trees"][tree]["code"] = "another-commit"
        path.write_text(json.dumps(kept))
        before = (first / "run.json").read_bytes()
        land.check_line(self.turn)
        self.exhaust()
        self.assertEqual(len(self.prepared), 1)
        self.assertEqual(self.checks[-1][0], [SUITE])
        checks = len(self.checks)
        # its repair holds the line from then on, as for a target with no pass at all
        later = self.member("later", joined=2)
        for _ in range(2):
            land.check_line(self.turn)
        self.assertEqual(len(self.checks), checks)
        self.assertEqual(len(self.prepared), 1)
        self.wake.assert_not_called()
        self.assertEqual((first / "run.json").read_bytes(), before)
        self.assertNotIn("land", self.wait(later))
        self.assert_cleaned()

    def test_a_pass_records_the_ak_commit_it_started_on(self):
        # an update installed while the suite runs is not the commit that checked it
        head = ["commit-a"]
        git = run.git

        def installed(cwd, *args, **kw):
            if Path(cwd) == config.REPO and args == ("rev-parse", "HEAD"):
                return head[0]
            return git(cwd, *args, **kw)

        def update_during(*args, **kw):
            head[0] = "commit-b"
            return self.check(*args, **kw)

        land._code.cache_clear()
        self.addCleanup(land._code.cache_clear)
        self.member()
        self.advance()
        with patch.object(run, "git", side_effect=installed), \
                patch.object(gate, "run_done_when", side_effect=update_during):
            land.check_line(self.turn)
        tree = self.wait(config.RUNS / "first")["land"]
        self.assertEqual(land.passed(self.turn, tree)["code"], "commit-a")

    def test_an_older_commits_green_prefix_blames_no_member_for_a_red_target(self):
        # first's stack passed under another ak commit: it is checked again, never trusted
        first = self.member()
        later = self.member("later", joined=2, **{"later.txt": "later\n"})
        self.advance(**{"broken.txt": "target breakage\n"})
        run.fetch(self.repo, "origin")
        tip = run.git(self.repo, "rev-parse", "origin/main")
        saved = record.read_state(first)
        with ExitStack() as opened:
            scratch, text = land._stack_member(self.repo, saved, tip, "origin/main", opened)
            self.assertFalse(text)
            tree = run.git(scratch, "rev-parse", "HEAD^{tree}")
            checks = land._landing_checks(first, saved, scratch, tip)
        land.note(self.turn, [run.git(self.repo, "rev-parse", "origin/main^{tree}")], "earlier",
                  checks=[SUITE])
        land.note(self.turn, [tree], "earlier", checks=checks)
        path = land._trees(self.turn)[0]
        kept = json.loads(path.read_text())
        for evidence in kept["trees"].values():
            evidence["code"] = "another-commit"
        path.write_text(json.dumps(kept))
        before = {directory: (directory / "run.json").read_bytes() for directory in (first, later)}
        land.check_line(self.turn)
        self.exhaust()
        self.wake.assert_not_called()
        self.assertEqual(len(self.prepared), 1)
        self.assert_parked(before)

    def test_a_target_this_landers_code_passed_is_still_probed_for_the_red_piece(self):
        first = self.member(**{"broken.txt": "branch breakage\n"})
        self.advance()
        land.note(self.turn, [run.git(self.repo, "rev-parse", "main^{tree}")], "earlier",
                  checks=[SUITE])
        land.check_line(self.turn)
        self.assertIn(SUITE, self.wait(first)["fix"]["line"])
        self.assertEqual([cmds for cmds, _, _ in self.checks], [["true", SUITE], [SUITE]])

    def test_only_the_repair_lands_until_the_target_tree_changes(self):
        first, later, before = self.red_line()
        self.exhaust()
        self.assertEqual(len(self.prepared), 1)
        repair = self.prepared[0][0]
        branch = self.ready_repair(repair)
        self.assertEqual([directory.name for directory, _ in land.line(self.turn)],
                         [repair.name, first.name, later.name])
        land.check_line(self.turn)
        tree = self.wait(repair)["land"]
        self.wake.assert_called_once_with(repair.name, unittest.mock.ANY)
        self.assert_parked(before)
        checks = len(self.checks)
        land.check_line(self.turn)
        self.assertEqual(len(self.checks), checks)
        self.assert_parked(before)
        run.git(self.repo, "merge", "--ff-only", branch)
        run.git(self.repo, "push", "origin", "main")
        with record.record(repair) as state:
            state.update(state="pass", merged=True)
        self.wake.reset_mock()
        land.check_line(self.turn)
        self.assertEqual(self.wait(first)["land"], tree)
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [first.name])
        self.assertEqual(self.wait(later)["land"], tree)
        # The repair's green tree is first's too, but first's own `# once` check still runs.
        self.assertEqual(len(self.checks), checks + 1)
        self.assertIn("true", self.checks[-1][0])

    def test_a_repair_counts_a_failed_required_check_but_not_the_targets_red(self):
        self.red_line()
        self.exhaust()
        repair = self.prepared[0][0]
        branch = self.ready_repair(repair)
        run.git(self.repo, "checkout", branch)
        run.git(self.repo, "checkout", "origin/main", "--", "broken.txt")
        self.commit("leave the target red")
        identity = run.commit_identity(self.repo)
        run.git(self.repo, "checkout", "main")
        with record.record(repair) as state:
            state["review"].update(identity)
        land.check_line(self.turn)
        self.assertIn("piece", self.wait(repair)["fix"])
        history.start_run(repair.name, started_at=1)
        lp = SimpleNamespace(state=record.read_state(repair), wt=self.repo,
                             base_sha=state["base_sha"], write=lambda: None, log=lambda _: None)
        with patch.object(roundloop, "integrate", return_value=False):
            deliver.land_from_line(lp, "origin/main", lambda: True)
        # the lander never probed the red target for it: its red says nothing of its review
        self.assertEqual(lp.state["landing_reds"], 1)
        self.assertEqual(history.get(repair.name)["landing_breaks"], 0)
        log = repair / "pr-checks.log"
        log.write_text("required checks failed: unit\n")
        lp.state["waiting_on"] = {"line": self.turn.name,
                                  "fix": {"line": "required checks failed: unit", "log": str(log)}}
        with patch.object(roundloop, "integrate", return_value=False):
            deliver.land_from_line(lp, "origin/main", lambda: True)
        self.assertEqual(history.get(repair.name)["landing_breaks"], 0)
        self.assertEqual(len(lp.state["landing_red_patches"]), 1)

    def test_a_green_bare_target_wakes_only_the_members_that_fail(self):
        first = self.member(**{"broken.txt": "branch breakage\n"})
        later = self.member("later", joined=2, **{"broken.txt": "other breakage\n"})
        self.advance()
        land.check_line(self.turn)
        self.assertIn(SUITE, self.wait(first)["fix"]["line"])
        self.assertIn(SUITE, self.wait(later)["fix"]["line"])
        self.assertCountEqual([call.args[0] for call in self.wake.call_args_list],
                              [first.name, later.name])
        self.assertEqual(len(self.checks), 3)
        self.assertIsNotNone(land.passed(self.turn, run.git(self.repo, "rev-parse",
                                                          "origin/main^{tree}")))
        self.assertEqual(self.prepared, [])
        with record.record(first) as state:
            state["state"] = "running"
        land.check_line(self.turn)
        self.assertIn("fix", self.wait(later))
        self.assertEqual(len(self.checks), 3)
        self.assertEqual(self.prepared, [])

    def test_a_recorded_green_target_is_still_probed_for_the_red_piece(self):
        first = self.member(**{"broken.txt": "branch breakage\n"})
        self.advance()
        run.fetch(self.repo, "origin")
        tree = run.git(self.repo, "rev-parse", "origin/main^{tree}")
        land.note(self.turn, [tree], "earlier")
        land.check_line(self.turn)
        self.assertIn("fix", self.wait(first))
        self.assertEqual(len(self.checks), 2)
        self.assertEqual(self.prepared, [])

    def test_a_covered_red_target_gets_a_probe_and_waits_on_its_repair(self):
        suite = "test -f base.txt && { test ! -f a.txt || test -f b.txt; }"
        first = self.member("first", **{"a.txt": "a\n"})
        second = self.member("second", joined=2, **{"b.txt": "b\n"})
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        with patch.object(fixture.gate, "derived_heavy_limit", return_value=1):
            land.check_line(self.turn)
        tree = self.wait(first)["land"]
        self.assertNotEqual(land.passed(self.turn, tree)["tested"], tree)
        with record.record(second) as state:
            state.update(state="stopped")
            state.pop("waiting_on")
        with record.record(first) as state:
            state.update(state="running", pid=5678)
        third = self.member("third", joined=3, **{"c.txt": "c\n"})
        before = {third: (third / "run.json").read_bytes()}
        self.checks.clear()
        self.wake.reset_mock()
        with patch.object(record, "process_active", side_effect=lambda state: state.get("pid") == 5678):
            land.check_line(self.turn)
        self.assertEqual(self.checks, [])
        self.assert_parked(before)
        self.assertEqual(self.prepared, [])
        # Once the covered prefix delivers, the target itself can be probed and repaired.
        run.git(self.repo, "checkout", "ak/first")
        run.git(self.repo, "rebase", "origin/main")
        self.assertEqual(run.git(self.repo, "rev-parse", "HEAD^{tree}"), tree)
        run.git(self.repo, "push", "origin", "HEAD:main")
        run.git(self.repo, "checkout", "main")
        with record.record(first) as state:
            state.update(state="pass", merged=True)
            state.pop("waiting_on")
        self.checks.clear()
        self.wake.reset_mock()
        land.check_line(self.turn)
        self.exhaust()
        self.assertEqual([cmds for cmds, _, _ in self.checks], [["true", suite]] + [[suite]] * 2)
        self.assertEqual(len(self.prepared), 1)
        self.assert_parked(before)
        self.wake.assert_not_called()
        # Covered evidence must not bypass a repair already holding this target either.
        land.check_line(self.turn)
        self.assertEqual(len(self.checks), 3)
        self.assertEqual(len(self.prepared), 1)
        self.assert_parked(before)
        self.wake.assert_not_called()
        self.assert_cleaned()

    def assert_skipped_head(self, failure, target_red=True):
        first = self.member(**{"base.txt": "branch\n"})
        later = self.member("later", joined=2,
                            **({} if target_red else {"broken.txt": "branch breakage\n"}))
        last = self.member("last", joined=3, **{"last.txt": "last\n"})
        if failure == "unavailable":
            with record.record(first) as state:
                state["review"]["head_sha"] = "f" * 40
        head = record.read_state(first)["review"]["head_sha"]
        self.advance(**{"base.txt": "target\n",
                        **({"broken.txt": "target breakage\n"} if target_red else {})})
        before = {directory: (directory / "run.json").read_bytes()
                  for directory in (later, last)}
        git_out = run.git_out

        def checkout(repo, *args, **kw):
            if failure == "checkout" and args[:2] == ("worktree", "add") and args[-1] == head:
                return 1, "checkout failed"
            return git_out(repo, *args, **kw)

        with patch.object(gitcall, "git_out", side_effect=checkout):   # add_worktree runs inside gitcall
            land.check_line(self.turn)
            if target_red:
                self.wake.assert_called_once_with(first.name, unittest.mock.ANY)
                # The fake wake leaves the head inactive, so the next pass retries it.
                self.wake.reset_mock()
                self.exhaust()
        self.assertIn({"unavailable": f"ERROR: reviewed commit {head} is unavailable",
                       "checkout": f"ERROR: checkout of {head} failed"}.get(failure, "rebase of origin/main failed"),
                      self.wait(first)["fix"]["line"])
        self.assertIn("Tree: ", (later / "target-probe.log").read_text())
        if target_red:
            self.assert_parked(before)
            self.wake.assert_called_once_with(first.name, unittest.mock.ANY)
            self.assertEqual(len(self.prepared), 1)
        else:
            self.assertIn(SUITE, self.wait(later)["fix"]["line"])
            self.assertCountEqual([call.args[0] for call in self.wake.call_args_list],
                                  [first.name, later.name, last.name])
            self.assertIn("land", self.wait(last))
            self.assertEqual(self.prepared, [])
        self.assert_cleaned()

    def test_a_conflicting_head_leaves_red_target_followers_unblamed(self):
        self.assert_skipped_head("conflict")

    def test_an_unavailable_head_leaves_red_target_followers_unblamed(self):
        self.assert_skipped_head("unavailable")

    def test_a_failed_head_checkout_leaves_red_target_followers_unblamed(self):
        self.assert_skipped_head("checkout")

    def test_a_green_target_blames_the_red_follower_after_a_skipped_head(self):
        self.assert_skipped_head("conflict", target_red=False)

    def test_another_commit_with_the_same_red_tree_gets_no_probe_or_repair(self):
        _, _, before = self.red_line()
        self.exhaust()
        self.assertEqual(len(self.prepared), 1)
        run.git(self.repo, "commit", "--allow-empty", "-m", "same target tree")
        run.git(self.repo, "push", "origin", "main")
        land.check_line(self.turn)
        self.assertEqual(len(self.prepared), 1)
        self.assertEqual(len(self.checks), 3)
        self.assert_parked(before)
        self.wake.assert_not_called()

    def test_an_unmerged_repair_holds_its_tree_without_blame_or_relaunch(self):
        _, _, before = self.red_line()
        self.exhaust()
        self.assertEqual(len(self.prepared), 1)
        repair = self.prepared[0][0]
        for ending in ("fail", "blocked", "pass", "error", "stopped"):
            with self.subTest(ending=ending):
                with record.record(repair) as state:
                    state.update(state=ending, slot_waiting=False, finished_at=time.time())
                    if ending == "error":
                        transitions.schedule_error_retry(state)
                land.check_line(self.turn)
                self.assertEqual(len(self.prepared), 1)
                self.assertEqual(len(self.checks), 3)
                self.assert_parked(before)
                self.wake.assert_not_called()

    def test_a_not_needed_repair_releases_the_same_target_tree(self):
        suite = f"{SUITE} && test ! -f ../flake"
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {suite}\n---\n")
        self.commit("declare transient suite")
        run.git(self.repo, "push", "origin", "main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        first = self.member()
        later = self.member("later", joined=2)
        self.advance()
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        flake = config.WT / "flake"
        config.WT.mkdir(parents=True, exist_ok=True)
        flake.write_text("transient\n")
        land.check_line(self.turn)
        self.exhaust()
        self.assertEqual(len(self.prepared), 1)
        self.wake.assert_not_called()
        flake.unlink()
        with record.record(self.prepared[0][0]) as state:
            state.update(state="not_needed", slot_waiting=False)
        land.check_line(self.turn)
        self.assertIn("land", self.wait(first))
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [first.name])
        self.assertEqual(len(self.prepared), 1)
        self.assertEqual(len(self.checks), 4)
        self.assertEqual(run.git(self.repo, "rev-parse", "origin/main^{tree}"), tree)
        self.assertEqual(self.wait(later)["land"], self.wait(first)["land"])
        self.assert_cleaned()

    def test_a_reverted_target_tree_gets_a_new_repair_after_the_old_one_merged(self):
        _, _, before = self.red_line()
        self.exhaust()
        tree = run.git(self.repo, "rev-parse", "origin/main^{tree}")
        repair = self.prepared[0][0]
        branch = self.ready_repair(repair)
        land.check_line(self.turn)
        run.git(self.repo, "merge", "--ff-only", branch)
        run.git(self.repo, "push", "origin", "main")
        with record.record(repair) as state:
            state.update(state="pass", merged=True)
        run.git(self.repo, "revert", "--no-edit", "HEAD")
        run.git(self.repo, "push", "origin", "main")
        self.assertEqual(run.git(self.repo, "rev-parse", "HEAD^{tree}"), tree)
        self.wake.reset_mock()
        land.check_line(self.turn)
        self.exhaust()       # the tip moved: the ladder starts over, and climbed, repairs again
        self.assertEqual(len(self.prepared), 2)
        new = self.prepared[1][0]
        self.assertNotEqual(new, repair)
        self.assertEqual(record.read_state(new)["repair_tip"],
                         run.git(self.repo, "rev-parse", "origin/main"))
        self.assert_parked(before)
        self.wake.assert_not_called()
        checks = len(self.checks)
        land.check_line(self.turn)
        self.assertEqual(len(self.prepared), 2)
        self.assertEqual(len(self.checks), checks)
        self.assert_parked(before)
        self.assert_cleaned()

    def test_a_crash_after_launch_reuses_the_receipt_without_another_probe(self):
        first = self.member()
        self.advance(**{"broken.txt": "target breakage\n"})
        before = {first: (first / "run.json").read_bytes()}
        start = run.start_followups

        def crash(*args, **kw):
            start(*args, **kw)
            raise RuntimeError("crash after receipt")

        with patch.object(handback, "start_followups", side_effect=crash):
            land.check_line(self.turn)
            self.exhaust()
        land.check_line(self.turn)
        self.assertEqual(len(self.prepared), 1)
        self.assertEqual(len(self.checks), 3)
        self.assert_parked(before)
        self.wake.assert_not_called()

    def test_a_pr_mending_the_target_is_checked_past_a_repair_that_cannot_start(self):
        first = self.member()
        self.advance(**{"broken.txt": "target breakage\n"})
        pull = self.member("pull", joined=2)
        run.git(self.repo, "fetch", "origin", "main")
        tip = run.git(self.repo, "rev-parse", "origin/main")
        tree = run.git(self.repo, "rev-parse", "origin/main^{tree}")
        run.git(self.repo, "checkout", "ak/pull")
        run.git(self.repo, "merge", "--no-edit", "origin/main")
        run.git(self.repo, "rm", "broken.txt")
        self.commit("repair the target in the PR")
        identity = run.commit_identity(self.repo)
        run.git(self.repo, "checkout", "main")
        with record.record(pull) as state:
            state.update(review_pr="https://github.com/acme/app/pull/7",
                         review={**state["review"], **identity})
        # the last repair let go of the red unmended, and the first member's seat has closed
        repair = config.RUNS / "old-repair"
        repair.mkdir()
        record.save_state(repair, {"run_id": repair.name, "state": "blocked", "repair_tip": tip,
                                   "finished_at": time.time() - 3601})
        land.note(self.turn, [], first.name, red={tree: {"run": repair.name, "probe": {
            "sha": tip, "command": SUITE, "check": f"{SUITE}  # once", "text": "target fails"}}})
        with patch.object(watch, "seat_closed", return_value=True), \
                patch.object(land, "_check_members", return_value={}) as checked:
            land.check_line(self.turn)
        self.assertEqual(self.prepared, [])
        self.assertEqual([member for member, _ in checked.call_args.args[1]], [pull])

    def test_a_check_waits_for_a_repair_only_while_that_can_land(self):
        going, landed = {"state": "running"}, {"merged": True}
        for last, left, tip in ((landed, 9, "new"), (landed, 9, "red"), (landed, 9, "other suite"),
                                (going, -9, "new"), ({"state": "fail"}, 9, "new"), ({"state": "waiting"}, 9, "new")):
            with self.subTest(last=last, tip=tip), patch.object(record, "read_state", side_effect=[going, last]), \
                    patch.multiple(land, _red=lambda *_: (0, {"run": "fix"}), _fetch_target=lambda _: (0, 0, tip, tip)), \
                    patch.object(gitcall, "declared_at", return_value=tip.replace("red", "new")), \
                    patch.object(time, "sleep", side_effect=lambda poll: self.assertLessEqual(poll, left)):
                self.assertEqual(land._mended(self.turn, {"base": "main"}, "red", "new", left, print),
                                 ("new", "new") if last == landed and tip == "new" else None)

    def test_a_changed_target_releases_the_line_while_the_repair_is_still_open(self):
        first, later, _ = self.red_line()
        self.exhaust()
        run.git(self.repo, "rm", "broken.txt")
        self.commit("target repaired externally")
        run.git(self.repo, "push", "origin", "main")
        land.check_line(self.turn)
        self.assertIn("land", self.wait(first))
        self.assertEqual(self.wait(later)["land"], self.wait(first)["land"])
        self.assertEqual(len(self.prepared), 1)
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [first.name])


if __name__ == "__main__":
    # Its repositories and boxes write some 160 MB: on the checkout's disk every other writer's
    # backlog can hold them up, toward the stop at ten times the recorded seconds.
    fixture.REPO = rerun_on_tmpfs(fixture.REPO)
    unittest.main(verbosity=2)
