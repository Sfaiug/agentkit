"""A merge made ahead of the whole suite (`behind` beside its `land`) is proven behind it.

It lands on whatever tree its clean rebase gives; a passed whole check of waiting members proves
what its target held, and the target's whole suite runs on its tip when no member waits.
Offline: real Git and suites in an acme sandbox, with fake wakes, repair launches and GitHub.
"""

from contextlib import closing, contextmanager, redirect_stdout
from functools import partial
import io
import json
import os
import shutil
import sqlite3
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_a_green_delivery_takes_its_turn_without_a_poll as deliveries
import test_lander as fixture
import test_lander_red_main as red_main
from fixtures.landing import proven
from test_a_red_is_narrowed_by_its_failed_tests import NAMED
from test_landing_red_on_the_tip_pauses import NAMING
from agentkit import (activity, bar_tasks, behind, config, deliver, delivery_latency, done_check, gate, gitcall,
                      handback, helper, history, host, land, landing_history, menu, orch, parsed, record, run, status,
                      statusbar, suite_times, terminal, turns, verification_result, watch, worker)

START = land.start_line     # the fixture fakes it
SUITE = red_main.SUITE
SPLIT = NAMING.replace("2/*) tests=$(ls test_*.sh)", "1/*) tests=test_tax.sh;; 2/*) tests=test_other.sh")

listed = partial(menu.task_projection, full_tests=True)      # as `ak run status` asks
told = lambda runs: [task for d, state in runs if (task := listed(state, run_dir=d))]


class ProvenBehind(fixture.LanderFixture, unittest.TestCase):
    setUp = red_main.RedMain.setUp
    prepare = red_main.RedMain.prepare
    member = red_main.RedMain.member
    delivering = deliveries.GreenDeliveryTurn.delivering

    def merge(self, name, upstreamed=False, **files):
        directory = self.member(name, **{f"{name}.txt": f"{name}\n", **files})
        with record.record(directory) as state:
            state["waiting_on"].update(land="0" * 40, behind=True)
        return self.land(directory, upstreamed)

    def land(self, directory, upstreamed=False):
        lp = self.delivering(directory, [])

        def merge():
            head = lp.state["delivery_sha"] = run.git(self.repo, "rev-parse", "HEAD")
            tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
            if lp.state["waiting_on"].get("behind"):
                self.assertEqual(deliver.merge_body(lp, head), ["--body", f"Suite-Follows-Tree: {tree}"])
            run.git(self.repo, "push", "origin", "HEAD:main")
            return deliver.merged(lp, "https://github.com/acme/widget/pull/7", "squash", "origin/main")
        if upstreamed:      # its merge went through and its record did not
            run.git(self.repo, "push", "origin", "HEAD:main")
        with patch.object(gitcall, "gh", return_value=(1, "no GitHub here")):
            deliver.land_from_line(lp, "origin/main", merge)
        run.git(self.repo, "checkout", "main")
        run.git(self.repo, "reset", "--hard", "origin/main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        return directory

    def owed(self):
        return [merge["run"] for merge in behind.owed(self.turn)]

    def observed(self):
        """The newest tip check's outcome, whether its seal is the tip's own suite, and its alert."""
        with closing(history._connect(readonly=True)) as db:
            cursor = db.execute("SELECT rowid AS id, * FROM landing_decisions WHERE decision='behind' "
                                "ORDER BY rowid DESC LIMIT 1")
            row = dict(zip([column[0] for column in cursor.description], cursor.fetchone()))
        self.assertIsNone(verification_result.reference(row["id"]))
        for column in ("verification_forecast", "verification_trial", "maintenance"):
            self.assertIsNone(row.get(column))
        line, tree, head = row["line"], row["tree_sha"], row["head_sha"]
        suite = gitcall.declared_at(self.repo, head, "tests")
        seal = landing_history._shadow_payload(line, tree, head, (tree, tree, (suite,)))
        if alert := json.loads(row.get("verification_alert") or "null"):
            alert["attempts"].sort()    # listed as the pieces end
        return row["outcome"], row.get("verification_shadow") == seal, alert

    def starts(self):
        with patch.object(orch, "start_in_slice", return_value=True):
            started = START(self.turn)
        with patch.object(land, "start_line") as line:
            watch.resume_waiting(log=lambda _: None)
        return started, line.called     # by a delivery's end, by the tick

    def test_one_pass_proves_every_merge_before_it_and_owes_the_one_made_meanwhile(self):
        first = self.merge("fix-a")
        self.assertEqual(behind.owed(self.turn)[0]["commit"], self.base)
        self.merge("fix-b")
        state = record.read_state(first)
        self.assertEqual([handback.final_check_line(state, []), status.status_final_check(first, state)],
                         ["final check: the whole suite follows the merge"] * 2)
        self.assertEqual((self.checks, self.starts()), ([], (True, True)))
        both, check = self.base, self.gate_run
        history.start_run("fix-b", started_at=1)

        def merging(*args, **kw):
            self.merge("fix-c")
            return check(*args, **kw)
        with patch.object(self, "gate_run", merging):
            land.check_line(self.turn)
        self.assertEqual([(cmds, kw["checked"][0].name, kw["checked"][3])
                          for cmds, _, kw in self.checks], [([SUITE], "fix-b", both)])
        self.assertEqual([gate._still_landing({"line": self.turn.name, "run_id": name})
                          for name in ("fix-b", "fix-c")], [False, True])
        self.assertEqual((self.owed(), self.starts()), (["fix-c"], (True, True)))
        with closing(history._connect(readonly=True)) as db:
            row, = db.execute("SELECT decision, outcome, line, run_id, head_sha, tree_sha, members, "
                              "batch_size, after_check, through_check FROM landing_decisions")
            self.assertEqual(row[:6], ("behind", "pass", self.turn.name, "fix-b", both,
                                       run.git(self.repo, "rev-parse", f"{both}^{{tree}}")))
            self.assertEqual((json.loads(row[6]), row[7]), (["fix-a", "fix-b"], 2))
            self.assertEqual(db.execute("SELECT kind, tree, exit FROM checks WHERE run_id=? "
                                        "AND rowid>? AND rowid<=?", ("fix-b", *row[8:])).fetchall(),
                             [("tip", both, 0)])
        land.check_line(self.turn)
        self.assertEqual(self.checks[1][2]["checked"][3], self.base)
        self.assertEqual((self.owed(), self.starts()), ([], (False, False)))
        self.assert_cleaned()

    def unproven(self):
        owed = behind.owed(self.turn)
        return [merge["run"] for merge in land._unproven(self.turn, owed, self.repo, self.base, print)]

    def test_a_passed_stack_proves_the_merges_its_target_held(self):
        self.merge("fix-a")
        self.merge("fix-b")
        owe = behind.owe
        with patch.object(behind, "owe", side_effect=lambda turn, _tip, name: owe(turn, None, name)):
            self.merge("unread")
        stack = [self.member(f"member-{n}", joined=n, **{f"{n}.txt": "x\n"}) for n in (1, 2)]
        overdue = behind.owed(self.turn)[0]["at"] + land.BATCH
        check = self.gate_run

        def merging(*args, **kw):
            self.merge("fix-c")
            return check(*args, **kw)

        with (patch.object(land.time, "time", return_value=overdue),
              patch.object(gate, "whole_checks_that_fit", return_value=1),
              patch.object(self, "gate_run", merging)):
            land.check_line(self.turn)
        self.assertEqual([(kw["checked"][0].name, kw["checked"][2]) for _, _, kw in self.checks],
                         [("member-2", "landing")])
        self.assertTrue(all("land" in self.wait(member) for member in stack))
        self.assertEqual(self.unproven(), ["fix-c"])
        self.assertEqual(set(behind.pending()), {"fix-c"})
        self.assertEqual([m["run"] for m in behind.owed(self.turn) if m.get("proven")],
                         ["fix-a", "fix-b", "unread"])
        self.assertNotIn("yielded", land.passes(self.turn))
        for member in stack:
            with record.record(member) as state:
                state["state"] = "stopped"
        self.member("member-3", joined=3, **{"3.txt": "x\n"})
        land.check_line(self.turn)
        self.assertEqual((len(self.checks), self.owed()), (2, []))

    def test_a_target_commit_whose_own_tree_passed_proves_earlier_merges_even_after_code_changes(self):
        self.merge("fix-a")
        first, second = self.merge("member-2"), self.merge("member-3")
        first_tree = run.git(self.repo, "rev-parse", "HEAD~1^{tree}")
        second_tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        land.note(self.turn, [first_tree], "earlier", checks=[SUITE], tested=second_tree)
        self.assertEqual(self.unproven(), ["fix-a", first.name, second.name])   # only covered
        land.note(self.turn, [second_tree], "earlier", checks=[SUITE])
        self.merge("fix-b")
        self.assertEqual(self.unproven(), ["fix-b"])
        with patch.object(land, "_code", return_value="d" * 40):    # ak updates: no evidence answers
            self.assertEqual(self.unproven(), ["fix-b"])

    def test_the_oldest_merges_own_commit_that_passed_proves_it(self):
        self.merge("fix-a")
        land.note(self.turn, [run.git(self.repo, "rev-parse", "HEAD^{tree}")], "earlier", checks=[SUITE])
        self.merge("fix-b")
        self.assertEqual(self.unproven(), ["fix-b"])

    def test_a_proven_merges_run_still_carries_the_check_and_the_repair_of_a_later_one(self):
        self.merge("fix-a", **{"test_tax.sh": "true\n", "AGENTS.md": f"---\ntests: {NAMING}\n---\n"})
        land.note(self.turn, [run.git(self.repo, "rev-parse", "HEAD^{tree}")], "earlier", checks=[NAMING])
        shutil.rmtree(self.merge("fix-b", **{"test_tax.sh": "exit 1\n"}))
        with (patch.object(gate, "derived_heavy_limit", return_value=2), patch.object(land, "_blame_tip")):
            for _ in range(2):
                land.check_line(self.turn)
        self.assertEqual(self.checks[0][2]["checked"][0].name, "fix-a")
        self.assertEqual((len(self.prepared), self.owed()), (1, ["fix-a", "fix-b"]))

    def test_one_merge_whose_tip_passed_already_settles_unrun_whether_its_commit_was_read_or_not(self):
        owe = behind.owe
        for name, unread in (("fix-a", False), ("fix-b", True)):
            with (self.subTest(name),
                  patch.object(land, "_check", side_effect=AssertionError("checked again")),
                  patch.object(land, "_waits_for_company", side_effect=AssertionError("waited"))):
                with patch.object(behind, "owe", side_effect=lambda turn, tip, name: owe(
                        turn, None if unread else tip, name)):
                    self.merge(name)
                self.assertEqual(behind.owed(self.turn)[0]["commit"], None if unread else self.base)
                land.note(self.turn, [run.git(self.repo, "rev-parse", "HEAD^{tree}")], "earlier", checks=[SUITE])
                land.check_line(self.turn)
                self.assertEqual(self.owed(), [])

    def test_a_merge_cut_off_unrecorded_is_owed_and_only_a_tip_its_suite_passed_settles_unrun(self):
        self.assertTrue(record.read_state(self.merge("fix-a", upstreamed=True))["on_target"])
        self.merge("fix-b")
        tree = run.git(self.repo, "rev-parse", "origin/main^{tree}")
        land.note(self.turn, [tree], "earlier", checks=["true"])
        with patch.object(land, "_check", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                land.check_line(self.turn)
            self.assertEqual(self.owed(), ["fix-a", "fix-b"])    # killed, it loses nothing
            land.note(self.turn, [tree], "earlier", checks=["true", SUITE])
            land.check_line(self.turn)
        self.assertEqual(self.owed(), [])

    def test_a_slow_green_tip_starts_its_suites_split_for_the_run_it_was_checked_under(self):
        self.merge("fix-a")
        self.merge("fix-b")
        check = self.gate_run

        def slow(*args, took, **kw):
            answer = check(*args, took=took, **kw)
            took[SUITE] = 240, 0
            return answer
        with patch.object(self, "gate_run", slow):
            land.check_line(self.turn)
        [(directory, _)] = self.prepared
        split = record.read_state(directory)
        self.assertEqual((split["split_suite"], split["followup"]["run"]), (SUITE, "fix-b"))
        self.assertEqual(self.owed(), [])

    def test_a_member_to_check_goes_first_and_the_newest_run_left_carries_the_tips_check(self):
        self.merge("fix-a")
        waiting = self.member("fix-c", joined=2, **{"c.txt": "c\n"})
        check = self.gate_run

        def merging(*args, **kw):
            shutil.rmtree(self.merge("fix-b"))
            return check(*args, **kw)

        with patch.object(self, "gate_run", merging):
            land.check_line(self.turn)
        self.assertIn("land", record.read_state(waiting)["waiting_on"])
        self.assertEqual((len(self.checks), self.owed(), self.unproven()),
                         (1, ["fix-a", "fix-b"], ["fix-b"]))
        land.check_line(self.turn)
        self.assertEqual((self.checks[1][2]["checked"][0].name, self.owed()), ("fix-a", []))

    def test_a_red_tip_that_names_no_test_climbs_the_ladder_and_then_gets_its_repair(self):
        self.merge("fix-a", **{"broken.txt": "broken\n"})
        now = [land.time.time()]
        with patch.object(land.time, "time", side_effect=lambda: now[0]):
            for step in range(1, len(turns.TRANSIENT_BACKOFF) + 2):
                self.assertEqual(self.prepared, [])
                for _ in range(2):      # the second not due yet, or its repair under way
                    land.check_line(self.turn)
                self.assertEqual(len(self.checks), step)
                now[0] += turns.transient_delay(step)
        self.assertEqual((len(self.prepared), self.owed()), (1, ["fix-a"]))

    def test_only_a_new_failure_restarts_the_retry_wait(self):
        first = self._done_merge("fix-a")
        self.advance(**{"broken.txt": "broken\n"})
        original, = behind.owed(self.turn)
        state = record.read_state(first)

        def waiting(age):
            expected = "waiting", f"live, waiting for full tests {age}"
            self.assertEqual(bar_tasks.read("seat"), [])
            self.assertEqual(status._activity(first, state), expected)

        with patch.object(time, "time", return_value=original["at"] + 4300) as now:
            land.check_line(self.turn)
            failed = now.return_value
            waiting("<1m")
            deploying = dict(state, finished_at=failed, live_at=None, health={"command": "true"}, deployed="true")
            self.assertEqual(menu.task_projection(deploying, run_dir=first).reason, "waiting for deployment")
            now.return_value += 61
            with (patch.dict(os.environ, {"AK_MAX_RUNS": "4"}),
                  patch.object(gate, "fits_whole", return_value=False),
                  patch.object(gate, "green_seconds", return_value=2000)):
                land.check_line(self.turn)
            self.assertIn("suite_hold", land.passes(self.turn))
            self.assertEqual(behind.owed(self.turn), [dict(original, failed_at=failed)])
            waiting("1m")
            with self.inspecting(lambda: self.moving(lambda: told([(first, state)]))):
                land.check_line(self.turn)
            self.assertEqual(len(self.checks), 2)
            waiting("<1m")
            self.assertEqual(behind.owed(self.turn), [dict(original, failed_at=now.return_value)])

    def test_invalid_retry_dates_leave_the_original_wait(self):
        first = self._done_merge("fix-a")
        original, = behind.owed(self.turn)
        at = original["at"]
        for bad in (True, "wrong", [], float("nan"), float("inf"), at - 1, at + 301):
            self.turn.with_suffix(".behind").write_text(json.dumps([dict(original, failed_at=bad)]))
            task = listed(record.read_state(first), run_dir=first, now=at + 300)
            self.assertEqual((task.reason, task.since), ("live, waiting for full tests", at))

    def test_a_failed_attempt_cannot_mark_proven_settled_or_replaced_receipts(self):
        with patch.object(time, "time", return_value=100) as now:
            for name in ("proven", "gone", "again", "moved", "still"):
                behind.owe(self.turn, self.base, name)
            attempted = behind.owed(self.turn)
            behind.prove(self.turn, ["proven"])
            behind.settle(self.turn, ["gone", "again", "moved"])
            behind.owe(self.turn, None, "moved")
            now.return_value += 1
            behind.owe(self.turn, self.base, "again")
            proven, still, moved, again = behind.owed(self.turn)
            behind.failed(self.turn, attempted)
            self.assertEqual(behind.owed(self.turn),
                             [proven, dict(still, failed_at=now.return_value), moved, again])

    def test_a_retry_date_is_optional_but_a_stop_still_reaches_the_lander(self):
        self.merge("fix-a", **{"broken.txt": "broken\n"})
        original = behind.owed(self.turn)
        with patch.object(time, "time", return_value=original[0]["at"] + 60) as now:
            with behind._locked(self.turn):
                land.check_line(self.turn)
            for step, error in enumerate((OSError, record.StopRequested, gitcall.Stopped), 1):
                now.return_value += turns.transient_delay(step)
                with patch.object(config, "replace_config", side_effect=error) as write:
                    if error is OSError:
                        land.check_line(self.turn)
                    else:
                        self.assertRaises(error, land.check_line, self.turn)
                    write.assert_called_once()
            self.assertEqual(len(self.checks), 4)
            self.assertEqual(behind.owed(self.turn), original)

    def test_a_red_tip_whose_named_tests_fail_again_alone_is_repaired_and_blamed_at_once(self):
        history.start_run("fix-b", started_at=1)
        self.merge("fix-a", **{"test_tax.sh": "exit 1\n", "AGENTS.md": f"---\ntests: {NAMING}\n---\n"})
        with record.record(self.merge("fix-b")) as state:
            state["launched_session"] = "gone"      # its seat closed since, it starts no repair
        with (patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(watch, "seat_closed", side_effect=lambda name: name == "gone"),
              patch.object(land, "_blame_tip") as walk):
            for _ in range(3):
                land.check_line(self.turn)
        self.assertEqual(walk.call_args.args[3:7], (self.base, NAMING, "2/2", ["test_tax.sh"]))
        walk.assert_called_once()
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("SELECT decision, outcome, run_id FROM landing_decisions").fetchall(),
                             [("behind", "fail", "fix-b")])
        self.assertEqual(self.observed(), ("fail", True, {
            "v": 1, "labels": landing_history._digests(["test_tax.sh"]), "flaky": [],
            "attempts": [1, 3]}))
        self.assertEqual((len(self.prepared), self.owed()), (1, ["fix-a", "fix-b"]))

    def over_named_red(self, suite=NAMED):
        """The target red in its suite's t_tax, under repair, and another command naming one too."""
        self.merge("earlier")
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n", "broken.txt": "yes"})
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        self.enterContext(patch.object(gate, "derived_heavy_limit", return_value=2))
        land.check_line(self.turn)
        self.assertEqual(land.red_tests(self.turn, run.git(self.repo, "rev-parse", "HEAD^{tree}")),
                         ["t_tax"])
        return NAMED.replace("broken.txt", "new.txt")

    def once(self, directory, command):
        path = directory / "task.md"
        path.write_text(path.read_text().replace("true  # once", f"{command}  # once"))

    def own_red(self, rewritten):
        """A stack's middle member fails its own command's t_tax: only its neighbours land over."""
        other = self.over_named_red()
        proven(self.repo, self.turn.name, other)
        ahead = self.member("ahead", 1, **{"ahead.txt": "ok"})
        culprit = self.member("culprit", 2, **{"new.txt": "bad"}, **(
            {"AGENTS.md": f"---\ntests: {other}\n---\n"} if rewritten else {}))
        if not rewritten:
            self.once(culprit, other)
        later = self.member("later", 3, **{"later.txt": "ok"})
        land.check_line(self.turn)
        land._excuse(self.turn, ["t_tax"], NAMED)   # found again, it is still no news to that fix
        fix = self.wait(culprit)["fix"]
        self.assertEqual((fix["command"], fix["tests"], fix.get("excused")), (other, ["t_tax"], None))
        self.assertEqual([self.wait(member).get("over") for member in (ahead, later)], [["t_tax"]] * 2)

    def test_a_rewritten_suites_own_red_is_not_the_targets_of_that_name(self):
        self.own_red(rewritten=True)

    def test_a_once_checks_own_red_is_not_the_targets_of_that_name(self):
        self.own_red(rewritten=False)

    def test_a_suite_landed_over_the_old_ones_red_is_excused_none_of_it(self):
        other = self.over_named_red()
        swap = self.member("swap", 1, **{"AGENTS.md": f"---\ntests: {other}\n---\n"})
        land.check_line(self.turn)
        self.assertEqual(self.wait(swap)["over"], ["t_tax"])
        self.land(swap)
        culprit = self.member("culprit", 2, **{"new.txt": "bad"})
        land.check_line(self.turn)
        self.assertEqual(self.wait(culprit)["fix"]["command"], other)

    def test_another_commands_flake_of_that_name_keeps_its_second_retry(self):
        self.over_named_red()
        goes = self.root / "goes"       # its piece fails whole, then once alone, then passes
        flaky = (f'case "$AK_SHARD" in 1/*) echo "${{AK_ONLY:+alone}}" >> {goes};; *) exit 0;; esac; '
                 + NAMED.replace("[ -f broken.txt ]", f"[ $(wc -l < {goes}) -lt 3 ]"))
        member = self.member("flaky", 1, **{"flaky.txt": "ok"})
        self.once(member, flaky)
        proven(self.repo, self.turn.name, flaky)
        land.check_line(self.turn)
        self.assertEqual(goes.read_text().splitlines(), ["", "alone", "alone", ""])
        self.assertEqual(self.wait(member).get("over"), ["t_tax"])

    def test_a_failed_whole_check_skips_to_the_last_midpoint_before_its_batch(self):
        self.advance(**{"test_tax.sh": "exit 0\n", "AGENTS.md": f"---\ntests: {NAMING}\n---\n"})
        for i in range(60):
            run.git(self.repo, "commit", "--allow-empty", "-m", str(i))
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        history.start_run("after", started_at=1)
        self.merge("before")
        self.merge("regress", **{"test_tax.sh": "exit 1\n"})
        bad = self.base
        self.merge("after")
        commits = run.git(self.repo, "rev-list", "--reverse", "--first-parent", "--max-count=64",
                          self.base).split()
        with (patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(history, "blame_merge", wraps=history.blame_merge) as blame):
            land.check_line(self.turn)
        self.assertEqual([(commits.index(kw["checked"][3]), kw["only"])
                          for _, _, kw in self.checks if kw["only"]],
                         [(i, ["test_tax.sh"]) for i in (0, 59, 61, 62)])
        blame.assert_called_once()
        self.assertEqual(blame.call_args.args[:2], (bad, "tip"))
        self.assertEqual((len(self.prepared), self.owed()), (1, ["before", "regress", "after"]))

    def test_a_failed_whole_check_with_missing_first_commit_keeps_the_ordinary_walk(self):
        self.advance(**{"test_tax.sh": "exit 0\n", "AGENTS.md": f"---\ntests: {NAMING}\n---\n"})
        for i in range(60):
            run.git(self.repo, "commit", "--allow-empty", "-m", str(i))
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        history.start_run("after", started_at=1)
        owe = deliver.owe_suite

        def unseen(*args, **kw):
            with patch.object(deliver, "remote_tip", side_effect=OSError("no answer")):
                return owe(*args, **kw)

        with patch.object(deliver, "owe_suite", unseen):
            self.merge("before")
        self.merge("regress", **{"test_tax.sh": "exit 1\n"})
        bad = self.base
        self.merge("after")
        self.assertEqual([merge["commit"] for merge in behind.owed(self.turn)[:2]], [None, bad])
        commits = run.git(self.repo, "rev-list", "--reverse", "--first-parent", "--max-count=64",
                          self.base).split()
        with (patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(history, "blame_merge", wraps=history.blame_merge) as blame):
            land.check_line(self.turn)
        self.assertEqual([(commits.index(kw["checked"][3]), kw["only"])
                          for _, _, kw in self.checks if kw["only"]],
                         [(i, ["test_tax.sh"]) for i in (0, 31, 47, 55, 59, 61, 62)])
        blame.assert_called_once()
        self.assertEqual(blame.call_args.args[:2], (bad, "tip"))
        self.assertEqual((len(self.prepared), self.owed()), (1, ["before", "regress", "after"]))

    def test_a_busy_whole_command_that_named_a_failure_still_polls(self):
        history.start_run("fix-api", started_at=1)
        suite = 'if [ ! -f tried ]; then touch tried; echo test_queue.sh >> "$AK_FAILED"; exit 75; fi'
        self.merge("fix-api", **{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        with patch.object(gate, "GATE_POLL", 0):
            land.check_line(self.turn)
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("SELECT exit FROM checks ORDER BY rowid").fetchall(),
                             [(gate.SUITE_BUSY,), (0,)])
        self.assertEqual((self.observed()[0], self.owed()), ("pass", []))

    def overlapping_repair(self, *, other="true\n", fixed="true\n", owed=True, early=False, suite=SPLIT):
        history.start_run("fix-a", started_at=1)
        self.merge("fix-a", **{"test_tax.sh": "exit 1\n", "AGENTS.md": f"---\ntests: {suite}\n---\n"})
        first = self.base
        self.stack.enter_context(patch.object(gate, "GATE_POLL", 0.1))
        self.stack.enter_context(patch.object(gate, "derived_heavy_limit", return_value=2))
        walk = self.stack.enter_context(patch.object(land, "_blame_tip"))
        land.check_line(self.turn)
        [(repair, _)] = self.prepared
        self.assertEqual(record.read_state(repair)["repair_tip"], first)
        history.start_run("fix-b", started_at=1)
        self.merge("fix-b", **{"test_other.sh": other})
        second, check = self.base, self.gate_run

        def finish(commit):
            with record.record(repair) as saved:
                saved.update(state="pass", merged=True, merge_sha=commit)
            if owed:
                behind.owe(self.turn, commit, repair.name)

        if early:
            fetch = land._fetch_target

            def merged_before_fetch(*args, **kw):
                finish(second)
                return fetch(*args, **kw)

            self.stack.enter_context(patch.object(land, "_fetch_target", merged_before_fetch))

        def merging(*args, **kw):
            if not kw["only"]:
                self.advance(**{"test_tax.sh": fixed, "test_other.sh": "true\n"})
                if not early:
                    finish(run.git(self.repo, "rev-parse", "HEAD"))
            return check(*args, **kw)

        with patch.object(self, "gate_run", merging):
            land.check_line(self.turn)
        self.assertEqual([call.args[3] for call in walk.call_args_list], [first, second])
        for tip in (first, second):
            tree = run.git(self.repo, "rev-parse", f"{tip}^{{tree}}")
            self.assertEqual(land.red_tests(self.turn, tree), ["test_tax.sh"])
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("SELECT head_sha, outcome FROM landing_decisions "
                                        "WHERE decision='behind' ORDER BY rowid").fetchall(),
                             [(first, "fail"), (second, "fail")])
        self.assertEqual(self.owed(), ["fix-a", "fix-b"] + ([repair.name] if owed else []))
        self.assertEqual([m["run"] for m in behind.owed(self.turn) if "failed_at" in m], ["fix-a", "fix-b"])
        named = json.dumps(["test_other.sh"] * (other == "exit 1\n" and suite == SPLIT) + ["test_tax.sh"])
        for name in ("fix-a", "fix-b"):
            state = record.read_state(config.RUNS / name)
            self.assertTrue(done_check.suite_since(name, state).endswith(f" in {named}\n"))
            with patch.object(history, "suite_reds", return_value=list("abcdefghijkl")):
                self.assertTrue(done_check.suite_since(name, state).endswith('"i", "j"] and 2 more\n'))
        self.assertIsNone(land.passed(self.turn, run.git(self.repo, "rev-parse", "HEAD^{tree}")))
        return [(kw["only"], kw["checked"][3]) for _, _, kw in self.checks if kw["only"]]

    def test_a_repair_merged_during_the_suite_must_pass_the_failure_on_the_new_tip(self):
        suite = ('if [ -n "$AK_ONLY" ] && grep -qx test_other.sh "$AK_ONLY" && [ ! -f waited ]; '
                 'then touch waited; exit 75; fi; ' + SPLIT)
        with patch.object(gate, "busy_turn", wraps=gate.busy_turn) as busy:
            probes = self.overlapping_repair(suite=suite, other="test -f once || { touch once; exit 1; }\n")
        busy.assert_called_once()
        self.assertEqual(self.observed()[2]["flaky"], landing_history._digests(["test_other.sh"]))
        self.assertEqual(probes, [(["test_tax.sh"], run.git(self.repo, "rev-parse", "HEAD"))])
        self.assertEqual(len(self.prepared), 1)

    def helper_exit(self, code, ran=b"", failed=b""):
        away = helper.Away("acme-helper", "key", "acme", "img", 1, 2, 820, 1, "", "", "")
        with (patch.object(helper, "start", return_value=(away, "")), patch.object(helper, "finish"),
              patch.object(helper, "reports", return_value=(ran, failed, b"", b"")),
              patch.object(helper, "piece", return_value=["bash", "-c", f"exit {code}"]) as piece):
            probes = self.overlapping_repair()
        self.assertTrue(piece.called)
        return len(probes), len(self.prepared)

    def test_a_helper_with_no_room_leaves_the_repeat_conclusive(self):
        self.assertEqual(self.helper_exit(helper.FULL), (1, 1))

    def test_a_busy_helper_that_ran_a_test_keeps_the_repair(self):
        self.assertEqual(self.helper_exit(gate.SUITE_BUSY, b"test_other.sh\n", b"test_other.sh\n"), (0, 2))

    def test_a_merged_repair_that_still_fails_gets_another_repair(self):
        probes = self.overlapping_repair(fixed="exit 1\n")
        head = run.git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(probes, [(["test_tax.sh"], head)])
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("SELECT exit, rerun FROM checks WHERE kind='tip' AND tree=?",
                                        (head,)).fetchall(), [(1, 0)])
        self.assertEqual(len(self.prepared), 2)

    def test_even_an_empty_busy_exit_ends_the_recheck(self):
        suite = ('if grep -qx true test_tax.sh && [ ! -f waited ]; then touch waited; exit 75; fi; ' + SPLIT)
        with patch.object(gate, "busy_turn", wraps=gate.busy_turn) as busy:
            probes = self.overlapping_repair(suite=suite)
        busy.assert_not_called()
        self.assertEqual((len(probes), len(self.prepared)), (1, 2))

    def assert_repair_without_probe(self, **kw):
        self.assertEqual((self.overlapping_repair(**kw), len(self.prepared)), ([], 2))

    def test_a_repair_owed_before_the_whole_check_cannot_excuse_its_failure(self):
        self.assert_repair_without_probe(early=True)

    def test_a_failure_never_reached_by_the_retries_keeps_the_repair(self):
        suite = NAMING.replace("code=1;", 'code=1; if [ -n "$AK_ONLY" ]; then break; fi;')
        # Both tests fail together. Each retry stops after tax, leaving the other unresolved.
        suite = suite.replace("$(ls test_*.sh)", '"test_tax.sh test_other.sh"')
        self.assert_repair_without_probe(suite=suite, other="exit 1\n")

    def test_a_retry_that_names_the_failure_without_running_it_keeps_the_repair(self):
        suite = ('if [ -n "$AK_ONLY" ] && [ -f test_other.sh ] && [ ! -f tried ]; then '
                 'touch tried; cat "$AK_ONLY" > "$AK_FAILED"; exit 1; fi; ' + NAMING)
        self.assert_repair_without_probe(suite=suite)

    def test_a_second_confirmed_piece_keeps_the_repair_without_a_probe(self):
        self.assert_repair_without_probe(other="exit 1\n")
        # The final check hears that failure alone: no red of an earlier go on its tip, nor of a check stopped since.
        state = record.read_state(config.RUNS / "fix-a")
        heard = done_check.suite_since("fix-a", state)
        with closing(history._connect(readonly=True)) as db:
            [(run_id, tip, tree, began)] = db.execute(
                "SELECT run_id, head_sha, tree_sha, started_at FROM landing_decisions "
                "WHERE decision='behind' ORDER BY rowid DESC LIMIT 1")
        checked = config.RUNS / run_id, None, "tip", tip
        with patch.object(history.time, "time", return_value=began - 1):
            history.test_reds(checked, {"1/2": ["test_earlier.sh"]}, ())
        self.assertEqual(done_check.suite_since("fix-a", state), heard)
        with self.assertRaises(record.StopRequested), landing_history.check(
                checked[0], {"waiting_on": {"line": self.turn.name}}, {"head_sha": tip, "tree_sha": tree},
                "behind", (["fix-a", "fix-b"], 2)):
            history.test_reds(checked, {"1/2": ["test_stopped.sh"]}, ())
            raise record.StopRequested("stopped")
        self.assertEqual(done_check.suite_since("fix-a", state), heard)

    def test_two_confirmed_pieces_spare_only_the_whole_replays_after_passes_alone(self):
        suite = NAMING.replace("2/*) tests=$(ls test_*.sh)",
                               '2/*) tests="tax.sh total.sh";; */4) tests=case${AK_SHARD%/*}.sh')
        recovers = 'test -n "$AK_ONLY" || { echo "FAIL $0 port in use"; exit 1; }\n'
        fails = 'echo "FAIL $0 wrong total"; printf "%16000s\\n" trace; exit 1\n'
        history.start_run("regress", started_at=1)
        directory = self.merge("regress", **{"AGENTS.md": f"---\ntests: {suite}\n---\n",
                               "case1.sh": recovers, "case3.sh": recovers,
                               "tax.sh": fails, "total.sh": "exit 1\n", "case4.sh": fails})
        # Room for both failures and 32 bytes per flaky record.
        with (patch.object(gate, "derived_heavy_limit", return_value=4),
              patch.object(turns, "PIECES_CAP", 2 * turns.OUT_CAP + 64),
              patch.object(land, "_repair_merge") as shortcut, patch.object(land, "_blame_tip")):
            land.check_line(self.turn)
        shortcut.assert_not_called()
        self.assertEqual((len(self.prepared), self.owed()), (1, ["regress"]))
        reds, flakes = ["tax.sh", "total.sh", "case4.sh"], ["case1.sh", "case3.sh"]
        self.assertEqual(self.observed(), ("fail", True, {
            "v": 1, "labels": landing_history._digests(reds), "flaky": landing_history._digests(flakes),
            "attempts": [2, 2, 3, 3]}))
        check = self.checks[0][2]
        self.assertEqual(check["pieces"][suite], {f"{i}/4": 1 for i in range(1, 5)})
        self.assertCountEqual(check["exits"], [[1, 0], [1, 0], [1, 1, 1], [1, 1, 1]])
        self.assertEqual(check["confirmed"][suite], {"2/4": reds[:2], "4/4": reds[2:]})
        with closing(history._connect(readonly=True)) as db:
            self.assertCountEqual(db.execute("SELECT test, flaky FROM test_reds WHERE kind='tip'"),
                                  [(name, 0) for name in reds] + [(name, 1) for name in flakes])
        text = (directory / "target-probe.log").read_text()
        for i in (1, 3):
            part = text.split(f"--- AK_SHARD={i}/4 ---\n[exit 1]\n")[1].split("\n\n")[0]
            self.assertIn("whole replay was omitted", part)
            self.assertIn("AK_SHARD=2/4 already fails the check, tax.sh total.sh", part)
            self.assertIn("AK_SHARD=4/4 already fails the check, case4.sh", part)
            self.assertIn(f"FAIL case{i}.sh port in use", text)
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        brief = land._red(self.turn, tree)[1]["probe"]["text"]
        for name in ("tax.sh", "case4.sh"):
            self.assertIn(f"FAIL {name} wrong total", brief)

    def test_one_confirmed_piece_spares_the_whole_replays_only_where_no_repair_can_excuse_it(self):
        suite = NAMING.replace("2/*) tests=$(ls test_*.sh)", "*/3) tests=case${AK_SHARD%/*}.sh")
        recovers = 'test -n "$AK_ONLY" || { echo "FAIL $0 port in use"; exit 1; }\n'
        flaky = recovers + 'echo "$0" > "$AK_FLAKY"\n'
        pr = {"review_pr": "https://github.com/acme/widget/pull/9"}
        repair = {"repair": {"target": "main", "command": suite}}
        self.stack.enter_context(patch.object(gate, "derived_heavy_limit", return_value=3))
        self.stack.enter_context(patch.object(land, "_blame_tip"))
        for name, fields, case, spared in (("pr", pr, recovers, True), ("repair", repair, recovers, True),
                                           ("ordinary", {}, recovers, False), ("unsure", pr, flaky, False)):
            with self.subTest(name):
                history.start_run(name, started_at=1)
                directory = self.merge(name, **{"AGENTS.md": f"---\ntests: {suite}\n---\n", "case1.sh": case,
                                                "case2.sh": case, "case3.sh": "exit 1\n"})
                with record.record(directory) as state:
                    state.update(fields)
                land.check_line(self.turn)
                check = self.checks[-1][2]
                self.assertEqual(check["confirmed"][suite], {"3/3": ["case3.sh"]})
                self.assertEqual(check["pieces"][suite], {f"{i}/3": 1 for i in (1, 2, 3)})
                red = [1, 0] if spared else [1, 0, 1]
                self.assertCountEqual(check["exits"], [red, red, [1, 1, 1]])
                self.assertEqual(self.observed()[0], "fail")
                self.assertIn(name, self.owed())

    def test_a_repair_not_owed_on_this_line_does_not_trigger_a_probe(self):
        self.assert_repair_without_probe(owed=False)

    def test_only_the_newly_owed_merge_of_the_previous_reds_repair_counts(self):
        names = ["test_tax.sh", "test_total.sh"]
        repair = config.RUNS / "fix-tax"
        repair.mkdir()
        tip, commit = "a" * 40, "b" * 40
        probe = {"command": NAMING, "sha": tip}
        red = {"probe": probe, "run": repair.name, "tests": names}
        saved = {"run_id": repair.name, "merged": True, "merge_sha": commit, "repair_tip": tip,
                 "repair": {"command": NAMING, "target": "main"}}
        behind.owe(self.turn, commit, repair.name)
        at = behind.owed(self.turn)[0]["at"]

        def matches(before=(), started=at, finished=at):
            return land._repair_merge(self.turn, before, "origin/main", NAMING, names[::-1], started, finished)

        land.note(self.turn, [], "fix-a", red={"old": red})
        for change in ({"run_id": "another"}, {"merged": False}, {"merge_sha": None},
                       {"merge_sha": "c" * 40}, {"repair_tip": "c" * 40}, {"waiting_on": {"line": "other"}},
                       {"repair": {"command": NAMING, "target": "other"}},
                       {"repair": {"command": "other", "target": "main"}}):
            record.save_state(repair, saved | change)
            self.assertFalse(matches(), change)
        record.save_state(repair, saved)
        self.assertEqual(matches(), commit)
        self.assertIsNone(matches(started=at + 1))
        self.assertIsNone(matches(finished=at - 1))
        self.assertFalse(matches(behind.owed(self.turn)))
        for change in ({"tests": names[:1]}, {"run": "another"}, {"probe": probe | {"command": "other"}}):
            land.note(self.turn, [], "fix-a", red={"old": red | change})
            self.assertFalse(matches(), change)
        with patch.object(behind, "owed", side_effect=OSError):
            self.assertFalse(matches())
        for stop in (gitcall.Stopped, record.StopRequested):
            with patch.object(behind, "owed", side_effect=stop):
                self.assertRaises(stop, matches)

    def test_only_a_complete_repeat_with_no_other_failures_can_recheck(self):
        part = {"command": NAMING, "piece": "2/2", "tests": ["test_tax.sh"]}
        red = {**part, "commit": self.base}
        attempt = dict(row=1, marks=[1], outcome="fail", evidence=([part], [], [[0], [1, 1, 1]]))
        reports = [("2/2", False, {"test_tax.sh"}), ("1/2", False, set()),
                   ("2/2", True, {"test_tax.sh"}), ("2/2", True, {"test_tax.sh"})]

        def recheck(attempts=reports, **change):
            return land._one_confirmed_piece(SimpleNamespace(**(attempt | change)), self.base, NAMING, red, attempts)

        self.assertTrue(recheck())
        self.assertFalse(recheck([reports[0], ("1/2", True, set()), *reports[2:]]))
        for last in (None, ("2/2", False, {"test_tax.sh"}), ("1/2", True, {"test_tax.sh"})):
            self.assertFalse(recheck(attempts=reports[:-1] + [last]))
        for change in ({"outcome": None}, {"row": None}, {"marks": [None]}, {"evidence": None},
                       {"evidence": ([part], part["tests"], [[0], [1, 1, 1]])}):
            self.assertFalse(recheck(**change), change)
        for exits in ([[1, 1, 1]], [[0], [1, 1]], [[0], [1, 0, 1]], [[1], [1, 1, 1]],
                      [[None], [1, 1, 1]], [[124, 0], [1, 1, 1]], [[0], [1, gate.OUT_OF_MEMORY, 1]],
                      [[1, 1, 1], [1, 1, 1]]):
            self.assertFalse(recheck(evidence=([part], [], exits)), exits)

    def test_a_tips_whole_check_keeps_only_what_its_own_run_showed(self):
        history.start_run("fix-a", started_at=1)
        self.merge("fix-a", **{"test_tax.sh": "true\n", "AGENTS.md": f"---\ntests: {NAMING}\n---\n"})
        times = self.root / "times.log"
        times.write_text("PASS  test_tax.sh (999s)\n")     # dearer alone than the whole check took
        suite_times.keep(self.repo, times)
        tax, check = landing_history._digests(["test_tax.sh"]), self.gate_run

        def ends(*, code=1, named=(), flaky=(), moved=False):
            def ran(cmds, cwd, *args, **kw):
                kw["marks"].append(code)
                kw["pieces"][NAMING] = {"1/2": 0, "2/2": code}
                kw["confirmed"][NAMING] = {"2/2": list(named)} if named else {}
                kw["flaky"].extend(flaky)
                kw["exits"].extend([[0], [1, code]])
                if moved:
                    (cwd / "test_tax.sh").write_text("false\n")
                return code == 0, "acme"
            return ran
        alert = {"v": 1, "labels": [], "flaky": [], "attempts": [1, 2]}
        for name, ran, expected in (
                ("costly", ends(named=["test_tax.sh"]), ("fail", True, {**alert, "labels": tax})),
                ("unlabelled", ends(), ("fail", True, alert)),
                ("flaky", ends(code=0, flaky=["test_tax.sh"]), ("pass", True, {**alert, "flaky": tax})),
                ("moved", ends(code=0, moved=True), ("fail", True, None)),
                ("memory", ends(code=gate.OUT_OF_MEMORY), ("short", True, None)),
                ("killed", ends(code=None), (None, True, None)),
                ("pass", check, ("pass", True, {**alert, "attempts": [1, 1]}))):
            with (self.subTest(name), patch.object(self, "gate_run", ran),
                  patch.object(gate, "derived_heavy_limit", return_value=2),
                  patch.object(land, "_answering", return_value={}),
                  patch.object(land, "_red", return_value=(None, None)),
                  patch.object(land, "_red_tip"), patch.object(land, "_flaked"),
                  patch.object(behind, "settle")):
                land.check_line(self.turn)
                self.assertEqual(self.observed(), expected)

    def test_it_waits_for_company_from_the_oldest_merge_owed(self):
        self.merge("fix-a")
        now = [(since := behind.owed(self.turn)[0]["at"]) + 200]
        with (patch.dict(os.environ, {"AK_MAX_RUNS": "4"}),
              patch.object(gate, "fits_whole", return_value=False) as fits,
              patch.object(gate, "green_seconds", return_value=100),
              patch.object(land.time, "time", side_effect=lambda: now[0])):
            self.merge("fix-b")
            (self.repo / "AGENTS.md").write_text("---\ntests: echo different\n---\n")
            with patch.object(land, "_scratch", wraps=land._scratch) as scratch:
                for _ in range(2):
                    land.check_line(self.turn)
                    now[0] += 10
                    self.assertEqual((self.checks, self.owed()), ([], ["fix-a", "fix-b"]))
                self.assertEqual(scratch.call_count, 0)
                now[0] = since + 301
                land.check_line(self.turn)
            self.assertEqual(scratch.call_count, 1)
        self.assertTrue(all(call.args[0] == SUITE for call in fits.call_args_list))
        self.assertEqual((len(self.checks), self.owed()), (1, []))

    def test_a_merge_during_the_suite_counts_idle_time_from_its_pass(self):
        self.merge("fix-a")
        since = behind.owed(self.turn)[0]["at"]
        check = self.gate_run

        def merging(*args, **kw):
            now.return_value += 70
            self.merge("fix-b")
            now.return_value += 90
            return check(*args, **kw)

        def reading():
            seconds = int(now.return_value - since)
            return host.IdleReading(seconds * 10**9, seconds * 3 * 100, 100)

        with (patch.dict(os.environ, {"AK_MAX_RUNS": "4"}),
              patch.object(land, "CHECKED", 60),
              patch.object(gate, "fits_whole", return_value=False),
              patch.object(gate, "green_seconds", return_value=1200),
              patch.object(gate, "green_cpus", return_value=3),
              patch.object(time, "time", return_value=since + 5) as now,
              patch.object(host, "idle_reading", side_effect=reading)):
            land.check_line(self.turn)
            self.assertEqual(self.checks, [])
            now.return_value += 60
            with patch.object(self, "gate_run", merging):
                land.check_line(self.turn)
            self.assertEqual(land.passes(self.turn)["took"], [160])
            now.return_value += 59
            land.check_line(self.turn)
            self.assertEqual((len(self.checks), self.owed()), (1, ["fix-b"]))
            now.return_value += 1
            land.check_line(self.turn)
            self.assertEqual((len(self.checks), self.owed()), (2, []))
            self.assertNotIn("idle", land.passes(self.turn))

    def test_hold_rereads_a_changed_tip_and_falls_back_to_scratch_when_unread(self):
        self.merge("fix-api")
        when = behind.owed(self.turn)[0]["at"]
        fresh = "test -f after.txt"
        now = [when + 30]
        with (patch.dict(os.environ, {"AK_MAX_RUNS": "4"}),
              patch.object(gate, "fits_whole", return_value=False) as fits,
              patch.object(gate, "green_seconds", return_value=100),
              patch.object(land.time, "time", side_effect=lambda: now[0]),
              patch.object(land, "_scratch", wraps=land._scratch) as scratch):
            land.check_line(self.turn)
            self.assertEqual((scratch.call_count, fits.call_args.args[0], self.owed()), (0, SUITE, ["fix-api"]))
            run.git(self.repo, "checkout", "-B", "update", "origin/main")
            (self.repo / "after.txt").write_text("yes\n")
            (self.repo / "AGENTS.md").write_text(f"---\ntests: {fresh}\n---\n")
            self.commit("replace the suite")
            run.git(self.repo, "push", "origin", "HEAD:main")
            narrow = "test -f base.txt"
            land.note(self.turn, [run.git(self.repo, "rev-parse", "HEAD^{tree}")], "earlier", checks=[narrow])
            (self.repo / "AGENTS.md").write_text(f"---\ntests: {narrow}\n---\n")
            now[0] += 30
            land.check_line(self.turn)
            self.assertEqual((scratch.call_count, fits.call_args.args[0], self.owed()), (0, fresh, ["fix-api"]))
            real = gitcall.declared_at
            late = lambda p, *a, **kw: None if os.path.samefile(p, self.repo) else real(p, *a, **kw)
            with patch.object(gitcall, "declared_at", side_effect=late):
                now[0] += 30
                land.check_line(self.turn)
                self.assertEqual((scratch.call_count, fits.call_args.args[0], self.checks, self.owed()),
                                 (1, fresh, [], ["fix-api"]))
                fits.return_value = True
                now[0] += 30
                land.check_line(self.turn)
            self.assertEqual((scratch.call_count, [c[0] for c in self.checks], self.owed()), (2, [[fresh]], []))

    def test_only_held_merges_show_the_wait_until_the_gate_takes_over(self):
        first = self._done_merge("fix-a")
        since = behind.owed(self.turn)[0]["at"]
        with (patch.dict(os.environ, {"AK_MAX_RUNS": "4"}),
              patch.object(gate, "fits_whole", return_value=False) as fits,
              patch.object(gate, "green_seconds", return_value=100),
              patch.object(time, "time", return_value=since + 200) as now,
              patch.object(land, "_scratch", wraps=land._scratch) as scratch):
            last = self._done_merge("fix-b")
            land.check_line(self.turn)
            now.return_value += 61
            land.check_line(self.turn)
            self.assertEqual(scratch.call_count, 0)
            self.assertEqual([task.reason for task in told((d, record.read_state(d)) for d in (first, last))],
                             ["live, waiting for test capacity"] * 2)
            state = record.read_state(first)
            limit = time.strftime("%H:%M", time.localtime(since + 300))
            self.assertEqual(status._activity(first, state),
                             ("waiting", f"live, waiting for test capacity 1m · hold ends by {limit}"))
            for change in (dict(pid=9999), dict(merge_sha="a" * 40), dict(finished_at=1)):
                self.assertEqual(listed(state | change, run_dir=first).reason,
                                 "live, waiting for full tests")
            late = self._done_merge("late")
            self.assertEqual(listed(record.read_state(late), run_dir=late).reason,
                             "live, waiting for full tests")
            behind.prove(self.turn, [last.name])
            self.assertIsNone(listed(record.read_state(last), run_dir=last))
            expired = listed(state, run_dir=first, now=since + 300)
            self.assertEqual(expired.reason, "live, waiting for full tests")

            def queued(*_args, **_kw):
                self.assertEqual(listed(state, run_dir=first).reason,
                                 "live, waiting for full tests")
                raise InterruptedError

            fits.return_value = True
            with patch.object(gate, "list_turn", queued), self.assertRaises(InterruptedError):
                land.check_line(self.turn)
            self.assertEqual(scratch.call_count, 1)

    def led(self):
        """What the next pass checks first: a run's name, or `tip`."""
        before = len(self.checks)
        land.check_line(self.turn)
        directory, _, kind, _ = self.checks[before][2]["checked"]
        return "tip" if kind == "tip" else directory.name

    def test_over_narrowed_kept_and_suiteless_checks_prove_no_owed_merges(self):
        self.over_named_red()
        aside = self.member("aside", 1, **{"aside.txt": "ok\n"})
        land.check_line(self.turn)
        self.assertEqual((self.wait(aside).get("over"), self.unproven()), (["t_tax"], ["earlier"]))
        with record.record(aside) as state:
            state["state"] = "stopped"
        mending = self.member("mending", 2, **{"mending.txt": "ok\n"})
        run.git(self.repo, "checkout", record.read_state(mending)["branch"])
        run.git(self.repo, "rm", "broken.txt")
        self.commit("mend beside repair")
        with record.record(mending) as state:
            state["review"]["head_sha"] = run.git(self.repo, "rev-parse", "HEAD")
        run.git(self.repo, "checkout", "main")
        land.check_line(self.turn)
        self.assertEqual(("land" in self.wait(mending), self.unproven()), (True, ["earlier"]))
        with record.record(mending) as state:
            state["state"] = "stopped"
        repair = self.prepared[0][0]
        red_main.RedMain.ready_repair(self, repair)
        land.check_line(self.turn)
        self.assertEqual(("land" in self.wait(repair), self.owed()), (True, []))
        self.land(repair)

        # Narrowed pass proves nothing until the whole check passes.
        proven(self.repo, self.turn.name, NAMED)
        self.merge("owed-narrow")
        good = self.member("good", 3, **{"good.txt": "ok\n"})
        self.member("bad", 4, **{"broken.txt": "bad\n"})
        whole, narrowed = land._check_tree, land._check_tests
        calls, narrow_passes = 0, 0

        def stop_second(*args, **kw):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise KeyboardInterrupt
            return whole(*args, **kw)

        def count_narrow(*args, **kw):
            nonlocal narrow_passes
            answer = narrowed(*args, **kw)
            if "land" in answer:
                narrow_passes += 1
            return answer

        with (patch.object(gate, "whole_checks_that_fit", return_value=1),
              patch.object(land, "_check_tree", side_effect=stop_second),
              patch.object(land, "_check_tests", side_effect=count_narrow)):
            self.assertRaises(KeyboardInterrupt, land.check_line, self.turn)
        self.assertGreater(narrow_passes, 0)
        self.assertEqual(self.unproven(), ["owed-narrow"])
        land.check_line(self.turn)
        self.assertEqual(("land" in self.wait(good), self.owed()), (True, []))
        self.land(good)

        # Kept check (cached evidence) proves nothing.
        self.merge("owed-kept")
        cached = self.member("cached", 5, **{"cached.txt": "ok\n"})
        tree = run.git(self.repo, "rev-parse", f"{record.read_state(cached)['branch']}^{{tree}}")
        land.note(self.turn, [tree], "earlier", checks=["true", NAMED])
        before = len(self.checks)
        land.check_line(self.turn)
        self.assertEqual((len(self.checks), "land" in self.wait(cached), self.unproven()),
                         (before, True, ["owed-kept"]))
        with record.record(cached) as state:
            state["state"] = "stopped"

        # A check in which the target's `tests:` command did not run proves nothing.
        partial = self.member("partial", 6, **{"partial.txt": "ok\n"})
        with patch.object(land, "_landing_checks", return_value=("true",)):
            land.check_line(self.turn)
        self.assertEqual(("land" in self.wait(partial), self.unproven()), (True, ["owed-kept"]))
        with record.record(partial) as state:
            state["state"] = "stopped"
        self.advance(**{"AGENTS.md": "---\n---\n"})
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        adder = self.member("adder", 7, **{"AGENTS.md": "---\ntests: true\n---\n"})
        land.check_line(self.turn)
        self.assertEqual(("land" in self.wait(adder), self.unproven()), (True, ["owed-kept"]))

    def test_a_stack_waits_for_company_from_the_oldest_unproven_merge_owed(self):
        with patch.object(time, "time", return_value=1000) as now:
            self.merge("fix-a")
            land.note(self.turn, [run.git(self.repo, "rev-parse", "HEAD^{tree}")], "earlier", checks=[SUITE])
            now.return_value = 1100
            self.merge("fix-b")
            waiting = self.member("fix-c", joined=1250, **{"c.txt": "c\n"})
            with (patch.dict(os.environ, {"AK_MAX_RUNS": "4"}),
                  patch.object(gate, "fits_whole", return_value=False),
                  patch.object(gate, "green_seconds", return_value=100)):
                now.return_value = 1399
                for _ in range(2):      # initial hold and _recheck_hold
                    land.check_line(self.turn)
                    self.assertEqual((self.checks, land.passes(self.turn)["suite_hold"]["ends"]),
                                     ([], 1400))
                now.return_value = 1400
                land.check_line(self.turn)
        self.assertEqual((len(self.checks), "land" in self.wait(waiting), self.owed()), (1, True, []))
        self.land(waiting)
        with patch.object(time, "time", return_value=2100) as now:
            self.merge("fix-d")
            earlier = self.member("fix-e", joined=2000, **{"e.txt": "e\n"})
            with (patch.dict(os.environ, {"AK_MAX_RUNS": "4"}),
                  patch.object(gate, "fits_whole", return_value=False),
                  patch.object(gate, "green_seconds", return_value=100)):
                now.return_value = 2299
                land.check_line(self.turn)
                self.assertEqual((len(self.checks), land.passes(self.turn)["suite_hold"]["ends"]),
                                 (1, 2300))
                now.return_value = 2300
                land.check_line(self.turn)
        self.assertEqual((len(self.checks), "land" in self.wait(earlier), self.owed()), (2, True, []))

    def test_a_red_target_still_gets_its_repair_from_a_stack_and_a_mending_member_proves_it(self):
        self.merge("fix-a", **{"test_tax.sh": "exit 1\n", "AGENTS.md": f"---\ntests: {NAMING}\n---\n"})
        proven(self.repo, self.turn.name, NAMING)
        waiting = self.member("fix-b", joined=2, **{"b.txt": "b\n"})
        overdue = behind.owed(self.turn)[0]["at"] + land.BATCH
        with (patch.object(land.time, "time", return_value=overdue),
              patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(land, "_blame_tip")):
            land.check_line(self.turn)
        self.assertEqual((self.checks[0][2]["checked"][0].name, self.checks[0][2]["checked"][2]),
                         ("fix-b", "landing"))
        self.assertTrue(land.unchecked(self.wait(waiting)))
        self.assertEqual((len(self.prepared), self.owed()), (1, ["fix-a"]))
        with record.record(waiting) as state:
            state["state"] = "stopped"
        self.advance(**{"test_tax.sh": "true\n"})
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        self.merge("fix-c", **{"test_tax.sh": "exit 1\n"})
        mender = self.member("mender", joined=3, **{"test_tax.sh": "true\n"})
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual(("land" in self.wait(mender), self.owed()), (True, []))

    def test_a_stopped_member_cannot_prove_the_target_it_never_lands_on(self):
        self.merge("broken", **{"test_tax.sh": "exit 1\n", "AGENTS.md": f"---\ntests: {NAMING}\n---\n"})
        # The same tree, but different checks: only the last member's stack runs.
        first = self.member("first", 1, **{"test_tax.sh": "true\n"})
        mender = self.member("mender", 2, **{"test_tax.sh": "true\n"})
        self.once(mender, "test -f test_tax.sh")
        check = self.gate_run

        def stop(*args, **kw):
            with record.record(mender) as state:
                state["state"] = "stopped"
            return check(*args, **kw)

        with patch.object(self, "gate_run", stop), patch.object(gate, "whole_checks_that_fit", return_value=1):
            land.check_line(self.turn)
        self.assertEqual([kw["checked"][0] for _, _, kw in self.checks], [mender])
        self.assertIn("land", self.wait(first))
        self.assertNotIn("land", self.wait(mender))
        self.assertEqual(self.owed(), ["broken"])
        with patch.object(gate, "derived_heavy_limit", return_value=2), patch.object(land, "_blame_tip"):
            land.check_line(self.turn)
        self.assertEqual((len(self.prepared), self.owed()), (1, ["broken"]))

    def test_an_unsplit_comparison_cannot_clear_or_replace_the_targets_split_red(self):
        suite = 'flag=price; [ -z "$AK_SHARD" ] || flag=broken; ' + NAMED.replace("broken.txt", "$flag.txt")
        self.over_named_red(suite)
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        price = self.member("price", 2, **{"price.txt": "bad"})
        land.check_line(self.turn)
        land._excuse(self.turn, ["t_tax"], suite)
        self.assertNotIn("excused", self.wait(price)["fix"])
        self.assertEqual(self.wait(price)["fix"]["failed"], ["t_tax"])
        self.assertEqual((land.red_tests(self.turn, tree), self.owed()), (["t_tax"], ["earlier"]))
        aside = self.member("aside", 3, **{"aside.txt": "ok"})
        land.check_line(self.turn)
        self.assertEqual(("land" in self.wait(aside), "over" in self.wait(aside)), (True, False))
        self.assertEqual(self.checks[-1][2]["known"], {})
        self.assertEqual((land.red_tests(self.turn, tree), self.owed()), (["t_tax"], []))
        with record.record(aside) as state:
            state["state"] = "stopped"
        red_main.RedMain.ready_repair(self, self.prepared[0][0])
        later = self.member("later", 101, **{"price.txt": "bad"})
        land.check_line(self.turn)
        self.assertIn(self.prepared[0][0].name, self.wait(later)["after"])
        self.assertEqual((land.red_tests(self.turn, tree), self.owed()), (["t_tax"], []))

    def test_an_owed_split_cannot_settle_an_unsplit_failure(self):
        self.merge("earlier", **{"AGENTS.md": '---\ntests: test -n "$AK_SHARD"\n---\n'})
        docs = self.member("docs", **{"docs.txt": "ok"})
        land.check_line(self.turn)
        self.assertTrue(land.unchecked(self.wait(docs)))
        shutil.rmtree(docs)
        with patch.object(turns, "transient_delay", return_value=0):
            self.assertEqual((self.led(), self.owed()), ("tip", ["earlier"]))

    def test_a_failed_behind_split_walks_the_consistently_quicker_confirmed_piece_after_repair(self):
        suite = NAMING.replace("2/*) tests=$(ls test_*.sh)",
                               "1/*) tests=test_wait.sh;; 2/*) tests=test_import.sh")
        history.start_run("fix-b", started_at=1)
        self.merge("fix-b", **{"test_wait.sh": "exit 1\n", "test_import.sh": "exit 1\n",
                               "AGENTS.md": f"---\ntests: {suite}\n---\n"})
        parked = self.member("fix-parked", joined=2, **{"p.txt": "p\n"})
        with record.record(parked) as state:
            state["waiting_on"]["fix"] = {"command": suite, "line": "old failure"}
        real_check, real_repeats = history.check, verification_result.tip_repeats
        clocks, lock, reads = {}, threading.Lock(), []

        @contextmanager
        def timed_check(checked, command, requested_at, place=None, narrow=False, **kw):
            with real_check(checked, command, requested_at, place, narrow, **kw) as ended:
                yield ended
            if ended.get("check"):
                rowid, share = ended["check"][0], command.split()[0]
                with lock:
                    req = clocks.get(share, 10_000.0)
                    start = req + 1.0
                    dur = ((120.5 if req < 10_100 else 121.5) if narrow and share == "AK_SHARD=1/2"
                           else (1.25 if req < 10_003 else 1.5) if narrow else 1.0)
                    clocks[share] = start + dur
                    with closing(sqlite3.connect(history.path())) as db, db:
                        db.execute("UPDATE checks SET requested_at=?, started_at=?, finished_at=? "
                                   "WHERE rowid=?", (req, start, start + dur, rowid))

        def read_after_repair(rowid):
            self.assertEqual(len(self.prepared), 1)
            got = real_repeats(rowid)
            reads.append((rowid, got))
            return got

        ticks = iter([10_000.0, 20_000.0])
        with (patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(history, "check", side_effect=timed_check),
              patch.object(landing_history, "time", SimpleNamespace(
                  time=lambda: next(ticks, 20_000.0), monotonic=landing_history.time.monotonic)),
              patch.object(verification_result, "tip_repeats", side_effect=read_after_repair),
              patch.object(land, "_blame_tip") as walk):
            for _ in range(2):
                land.check_line(self.turn)
        with closing(history._connect(readonly=True)) as db:
            rows = db.execute("SELECT rowid FROM landing_decisions WHERE decision='behind' "
                              "AND outcome='fail'").fetchall()
        self.assertEqual(rows, [(1,)])
        self.assertEqual(reads, [(1, {"1/2": (120.5, 121.5), "2/2": (1.25, 1.5)})])
        red = land._red(self.turn, run.git(self.repo, "rev-parse", "HEAD^{tree}"))[1]
        self.assertEqual((red["tests"], red["probe"]["piece"]), (["test_wait.sh"], "1/2"))
        self.assertEqual(self.wait(parked)["fix"]["excused"], ["test_wait.sh"])
        self.assertEqual((len(self.prepared), self.owed()), (1, ["fix-b"]))
        walk.assert_called_once()
        self.assertEqual(walk.call_args.args[5:7], ("2/2", ["test_import.sh"]))

    def test_a_single_named_failure_or_unfinished_decision_does_not_read_tip_repeats(self):
        history.start_run("fix-a", started_at=1)
        self.merge("fix-a", **{"test_tax.sh": "exit 1\n", "AGENTS.md": f"---\ntests: {NAMING}\n---\n"})
        with (patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(land, "_blame_tip") as walk,
              patch.object(verification_result, "tip_repeats") as reader):
            land.check_line(self.turn)
        reader.assert_not_called()
        self.assertEqual(walk.call_args.args[5:7], ("2/2", ["test_tax.sh"]))
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        head = run.git(self.repo, "rev-parse", "HEAD")
        state = {"waiting_on": {"line": self.turn.name}}
        with self.assertRaises(RuntimeError):
            with landing_history.check(config.RUNS / "fix-a", state, {"tree_sha": tree, "head_sha": head},
                                       "behind", (["fix-a"], 1), shadow=(tree, tree, (NAMING,))) as aborted:
                self.assertIsNone(aborted.row)
                raise RuntimeError("boom")
        self.assertIsNone(aborted.row)

    def test_a_failed_behind_split_without_a_launched_repair_keeps_the_original_walk(self):
        suite = NAMING.replace("2/*) tests=$(ls test_*.sh)",
                               "1/*) tests=test_wait.sh;; 2/*) tests=test_import.sh")
        history.start_run("fix-api", started_at=1)
        self.merge("fix-api", **{"test_wait.sh": "exit 1\n", "test_import.sh": "exit 1\n",
                                 "AGENTS.md": f"---\ntests: {suite}\n---\n"})
        with (patch.object(watch, "seat_closed", return_value=True),
              patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(land, "_blame_tip") as walk,
              patch.object(verification_result, "tip_repeats",
                           return_value={"1/2": (8.0, 9.0), "2/2": (1.0, 2.0)}) as reader):
            land.check_line(self.turn)
        self.assertEqual((self.observed()[:2], self.prepared, walk.call_count), (("fail", True), [], 1))
        reader.assert_not_called()
        self.assertEqual(walk.call_args.args[5:7], ("1/2", ["test_wait.sh"]))

    def test_cheaper_tip_walk_limits_fall_back_and_propagate_stops(self):
        suite = NAMING
        two = [{"command": suite, "piece": "1/2", "tests": ["test_wait.sh"]},
               {"command": suite, "piece": "2/2", "tests": ["test_import.sh"]}]
        three = [{"command": suite, "piece": "1/3", "tests": ["test_wait.sh"]},
                 {"command": suite, "piece": "2/3", "tests": ["test_mid.sh"]},
                 {"command": suite, "piece": "3/3", "tests": ["test_import.sh"]}]
        orig = ("1/2", ["test_wait.sh"])

        def make(parts=two, flaky=(), exits=([1, 1, 1], [1, 1, 1]), row=7, outcome="fail"):
            return SimpleNamespace(row=row, outcome=outcome,
                                   evidence=(list(parts), list(flaky), [list(c) for c in exits]))

        for label, attempt, measured, expected in (
                ("quicker", make(), {"1/2": (120., 121.), "2/2": (1., 1.)}, ("2/2", ["test_import.sh"])),
                ("original-quicker", make(), {"1/2": (1., 2.), "2/2": (10., 12.)}, orig),
                ("three-way-clear", make(three, exits=([1, 1, 1], [1, 1, 1], [1, 1, 1])),
                 {"1/3": (120., 121.), "2/3": (10., 12.), "3/3": (1., 2.)}, ("3/3", ["test_import.sh"])),
                ("three-with-pass", make(two, exits=([0], [1, 1, 1], [1, 1, 1])),
                 {"1/2": (120., 121.), "2/2": (1., 2.)}, ("2/2", ["test_import.sh"])),
                ("exact-tie", make(), {"1/2": (5., 5.), "2/2": (5., 5.)}, orig),
                ("boundary-tie", make(), {"1/2": (10., 20.), "2/2": (5., 10.)}, orig),
                ("crossing", make(), {"1/2": (2., 100.), "2/2": (1., 3.)}, orig),
                ("three-way-crossing", make(three, exits=([1, 1, 1], [1, 1, 1], [1, 1, 1])),
                 {"1/3": (100., 101.), "2/3": (1., 3.), "3/3": (2., 4.)}, ("1/3", ["test_wait.sh"])),
                ("none", make(), None, orig),
                ("missing-share", make(), {"1/2": (120., 121.)}, orig),
                ("extra-share", make(), {"1/2": (120., 121.), "2/2": (1., 1.), "3/3": (5., 5.)}, orig),
                ("bad-pair", make(), {"1/2": (120., 121.), "2/2": (1.,)}, orig),
                ("non-positive", make(), {"1/2": (120., 121.), "2/2": (0., 1.)}, orig),
                ("nan", make(), {"1/2": (120., 121.), "2/2": (float("nan"), 1.)}, orig),
                ("bool", make(), {"1/2": (120., 121.), "2/2": (True, 2.)}, orig)):
            with self.subTest(label), patch.object(verification_result, "tip_repeats",
                                                   return_value=measured) as reader:
                first = attempt.evidence[0][0]
                self.assertEqual(land._cheaper_tip_walk(attempt, suite, first["piece"], first["tests"]),
                                 expected)
                reader.assert_called_once_with(7)

        for label, exc in (("oserror", OSError("locked")), ("runtime", RuntimeError("bad"))):
            with self.subTest(label), patch.object(verification_result, "tip_repeats", side_effect=exc):
                self.assertEqual(land._cheaper_tip_walk(make(), suite, *orig), orig)
        for exc in (gitcall.Stopped, record.StopRequested, KeyboardInterrupt):
            with self.subTest(exc.__name__), patch.object(verification_result, "tip_repeats",
                                                          side_effect=exc()):
                with self.assertRaises(exc):
                    land._cheaper_tip_walk(make(), suite, *orig)

        for label, attempt, piece, again in (
                ("no-attempt", None, *orig),
                ("no-row", make(row=None), *orig),
                ("bool-row", make(row=True), *orig),
                ("not-fail", make(outcome=None), *orig),
                ("short", make(outcome="short"), *orig),
                ("no-evidence", SimpleNamespace(row=7, outcome="fail", evidence=None), *orig),
                ("single-part", make(two[:1], exits=([0], [1, 1, 1])), *orig),
                ("flaky-named", make(flaky=["test_f.sh"]), *orig),
                ("flaky-exit", make(exits=([1, 1, 1], [1, 1, 1], [1, 0])), *orig),
                ("killed", make(exits=([1, 1, 1], [1, 1, 1], [None])), *orig),
                ("timeout", make(exits=([1, 1, 1], [1, 1, 1], [124])), *orig),
                ("oom", make(exits=([1, 1, 1], [1, 1, 1], [gate.OUT_OF_MEMORY])), *orig),
                ("incomplete", make(exits=([1, 1, 1], [1, 1])), *orig),
                ("extra-triple", make(exits=([1, 1, 1], [1, 1, 1], [1, 1, 1])), *orig),
                ("other-cmd", make([two[0], {**two[1], "command": "other"}]), *orig),
                ("dup-piece", make([two[0], {**two[1], "piece": "1/2"}]), *orig),
                ("wrong-piece", make(), "2/2", ["test_wait.sh"]),
                ("wrong-tests", make(), "1/2", ["test_other.sh"])):
            with self.subTest(label), patch.object(verification_result, "tip_repeats") as reader:
                self.assertEqual(land._cheaper_tip_walk(attempt, suite, piece, again), (piece, again))
                reader.assert_not_called()

    def _done_merge(self, name, upstreamed=False, **fields):
        directory = self.merge(name, upstreamed)
        now = time.time()
        with record.record(directory) as state:
            state.update(state="pass", merge_sha=self.base, step="merge", finished_at=now, live_at=now)
            state.update(fields)
        return directory

    def inspecting(self, inspect):
        # Hold the test inside its box, after the supervisor is ready.
        launch = worker.boxed

        def boxed(cmd, limit, **kw):
            read, write = os.pipe()
            with open(read) as stdin, open(write, "w") as release:
                def observe():
                    with release:
                        inspect()
                wait = 'read -t 15; exec "$@"'
                return launch(["bash", "-c", wait, "_", *cmd], limit, on_spawn=observe, **dict(kw, stdin=stdin))

        return patch.object(worker, "boxed", boxed)

    def test_full_tests_show_in_the_run_list_alone_once_a_change_is_live(self):
        self.stack.enter_context(patch.object(watch, "start_live_probe"))
        self.stack.enter_context(patch.object(menu, "_SEAT_RECORDS", None))
        self.addCleanup(lambda: menu._SEAT_RECORDS and menu._SEAT_RECORDS.close())
        cfg, kept = config.load(), {}
        session = {"name": "seat", "repo": str(self.repo), "created": 1}
        one = self._done_merge("one")
        two = self._done_merge("two", upstreamed=True, final_check={"where": "landing"})
        deploy = self._done_merge("deploy", live_at=None, health={"command": "true"}, deployed="true")
        ds = [one, two, deploy, self._done_merge("stopped", state="stopped"),
              self._done_merge("ordinary", final_check={"where": "landing"}), self._done_merge("already")]
        behind.prove(self.turn, ["already"])
        saved = [(d / "run.json").read_bytes() for d in ds]
        waiting, moving = (2, "waiting"), (2, "moving")

        def tasks():
            records = [(d, record.read_state(d)) for d in ds]
            _, infos, *_ = menu.v5o_groups(cfg, [session], records, look=False, kept=kept)
            return {t.run: tuple(t) for t in infos[0]["tasks"]}

        with patch.object(parsed, "FRESH", 0), patch.object(os, "scandir", side_effect=PermissionError):
            self.assertEqual(told([(one, record.read_state(one))]), [])
        for read in (menu.seat_tasks, bar_tasks.read):
            with (patch.object(activity, "current", wraps=activity.current) as scans,
                  patch.object(behind, "_read_pending", wraps=behind._read_pending) as reads):
                self.assertEqual({t.run: tuple(t) for t in read("seat")}, {"deploy": waiting})
                self.assertEqual(reads.call_count, 0)
                self.assertEqual({c.args[0] for c in scans.call_args_list}, {deploy})

        def deploying():
            state = record.read_state(deploy)
            return activity.scope(deploy, "deployed", merge_sha=state["merge_sha"], pid=state["pid"],
                                  finished_at=state["finished_at"], interrupted_at=None)

        with deploying():
            self.assertEqual(menu.seat_tasks("seat"), [moving])
        self.assertEqual(tasks(), {"deploy": waiting})

        def inspect():
            self.moving(lambda: told((d, record.read_state(d)) for d in ds), 3)
            ds.append(self._done_merge("late"))
            self.assertEqual(tasks(), {"deploy": waiting})
            with patch.object(host, "frozen_cgroup", return_value="/held"):
                paused = told((d, record.read_state(d)) for d in ds)
                self.assertEqual({t.run: (tuple(t), t.reason) for t in paused}, {
                    "one": (waiting, "live, tests suspended"), "two": (waiting, "live, tests suspended"),
                    "deploy": (waiting, "waiting for deployment"),
                    "late": (waiting, "live, waiting for full tests")})
                with deploying():
                    self.assertEqual(menu.seat_tasks("seat"), [moving])
            current = record.read_state(one)
            for bad in ({"merge_sha": "b" * 40}, {"delivery_sha": "b" * 40}, {"pid": 9999}, {"finished_at": 1}):
                self.assertEqual(listed(current | bad, run_dir=one), waiting)
            for other in ({"started_at": current["finished_at"] + 1}, {"delivery_origin": str(self.remote), "target": "release"}):
                self.assertIsNone(listed(current | other, run_dir=one))
            with patch.object(statusbar, "_write") as write:
                statusbar.redress(session, {"word": "idle"})
            self.assertEqual(write.call_args.kwargs["task_text"],
                             statusbar._task_text([waiting]))
            with (patch.object(terminal, "content_width", return_value=120),
                  patch.object(status, "_reap", side_effect=lambda _, s: s)):
                for args in ([], ["--why"], ["--plain"]):
                    with redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(status.cmd_status(args), 0)
                    lines = [terminal.plain(line) for line in out.getvalue().splitlines()]
                    for name in ("one", "two", "deploy"):
                        self.assertIn("working", next(line for line in lines if line.startswith(name + " ")))
                    self.assertIn("waiting", next(line for line in lines if line.startswith("late ")))
                    for name in ("stopped", "ordinary", "already"):
                        row = next(line for line in lines if line.startswith(name + " "))
                        self.assertIn(("stopped" if name == "stopped" else "pass") if args == ["--plain"] else "done", row)
                    self.assertEqual(sum("running tests on " in line for line in lines), 3, args)

        with self.inspecting(inspect):
            land.check_line(self.turn)
        self.assertEqual(self.checks[0][2]["checked"][0], config.RUNS / "already")
        self.assertEqual([(d / "run.json").read_bytes() for d in ds[:-1]], saved)
        self.assertEqual(tasks(), {"deploy": waiting})
        with patch.object(terminal, "content_width", return_value=120), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([]), 0)
        after = [terminal.plain(line) for line in out.getvalue().splitlines()]
        for name in ("one", "two", "stopped", "ordinary", "already"):
            self.assertIn("done", next(line for line in after if line.startswith(name + " ")))
        for name in ("deploy", "late"):
            self.assertIn("waiting", next(line for line in after if line.startswith(name + " ")))

    def test_a_live_change_says_so_beside_two_machines_of_one_name(self):
        runs = [(d, record.read_state(d)) for d in map(self._done_merge, ("one", "two"))]
        checks = land.check_activity
        with patch.object(checks, "_machine", return_value=("mini", None)):
            found = [checks._Check("running tests", 1, place) for place in (None, "acme")]
        with patch.object(checks, "running_behind", side_effect=found):
            shown = status._status_activities(runs, time.time(), None, config.load(), False, ())
        self.assertEqual([shown[d][1].rsplit(" ", 1)[0] for d, _ in runs],
                         ["live, running tests on mini", "live, running tests on acme"])

    def test_behind_shards_retries_failure_isolation_and_defensive_evidence(self):
        live = self._done_merge("live")
        with record.record(one := self.merge("one")) as state:
            state["interrupted_at"] = 1  # Resumed worker dies before the health follower records merge_sha.
        two = self.merge("two", **{"test_tax.sh": "exit 1\n", "AGENTS.md": f"---\ntests: {NAMING}\n---\n"})
        # The lander sees the receipt before the worker saves the merge. The display sees its ending.
        done = dict(record.read_state(two), state="pass", finished_at=time.time(), merge_sha=self.base)
        with record.record(two) as state:
            state.update(merged=False, delivery_sha=None)
        members = [(one, record.read_state(one)), (two, done), (live, record.read_state(live))]
        seen = set()
        original = behind.owed(self.turn)
        late = config.RUNS / "late"

        def inspect():
            tasks = self.moving(lambda: told(members), 3)
            reaped = dict(members[0][1], state="interrupted", interrupted_at=time.time())
            self.moving(lambda: told([(one, reaped)]))
            seen.add(tuple(t.reason.split(" on ")[0] for t in tasks))
            if tasks[0].reason.startswith("isolating") and not late.exists():
                self._done_merge("late")
                now.return_value += 100

        with patch.object(activity, "progress", side_effect=record.StopRequested):
            self.assertRaises(record.StopRequested, land.check_line, self.turn)
        with (patch.object(gate, "derived_heavy_limit", return_value=2), self.inspecting(inspect),
              patch.object(time, "time", return_value=time.time() + 4300) as now):
            land.check_line(self.turn)
            self.assertEqual(behind.owed(self.turn)[:-1],
                             [dict(row, failed_at=now.return_value) for row in original])
            self.assertEqual(listed(record.read_state(late), run_dir=late).reason,
                             "live, waiting for full tests")
            self.assertEqual([t.reason for t in told(members[1:])],
                             ["waiting for full tests", "live, waiting for full tests"])
        self.assertEqual(seen, {(word, word, f"live, {word}") for word in
                                ("running tests", "retrying tests", "isolating a failure")})
        waiting = [(2, "waiting")] * 3
        self.assertEqual(told(members), waiting)
        with activity.scope(two, "behind", attempt="bad", children="bad"):
            self.assertEqual(told(members), waiting)
        bad = deliver.merge_lock_path("acme", "main").with_suffix(".behind")
        bad.write_text("{not-json")
        self.assertEqual(told(members), waiting)
        bad.unlink()
        self.turn.with_suffix(".behind").write_text(json.dumps([{"run": "two", "at": True, "commit": None}, "bad"]))
        self.assertEqual(told(members[1:]), [])
        self.turn.with_suffix(".behind").unlink()
        self.advance(**{"test_tax.sh": "true\n"})
        behind.owe(self.turn, self.base, "one")
        with patch.object(activity, "progress", side_effect=MemoryError):
            land.check_line(self.turn)
        self.assertEqual(self.owed(), [])

    def _whole_pass(self, suite, seconds=1, name="green", *, line=None, repo=None, decision="check"):
        prior = self.turn.parent / name
        prior.mkdir(exist_ok=True)
        project = repo or self.repo
        history.start_run(prior.name, repo=project)
        state = {"repo": str(project), "waiting_on": {"line": line or self.turn.name}}
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        identity = {"head_sha": self.base, "tree_sha": tree}
        kind = "tip" if decision == "behind" else "landing"
        with landing_history.check(prior, state, identity, decision, None,
                                   shadow=(tree, tree, (suite,))) as result:
            with history.check((prior, None, kind, self.base), suite, time.time()) as check:
                check.update(exit=0)
            result.outcome, result.marks = "pass", [0]
            result.evidence = ([], [], [[0]])
        with closing(history._connect()) as db, db:
            db.execute("UPDATE landing_decisions SET started_at=started_at-? WHERE run_id=?",
                       (seconds + 1, prior.name))
            db.execute("UPDATE checks SET requested_at=requested_at-?, started_at=finished_at-? "
                       "WHERE run_id=? AND command=?", (seconds + 1, seconds, prior.name, suite))

    def _tip_rows(self, run_id):
        with closing(history._connect(readonly=True)) as db:
            return db.execute("SELECT command, exit FROM checks WHERE run_id=? AND kind='tip' ORDER BY rowid",
                              (run_id,)).fetchall()

    def test_a_short_whole_pass_keeps_the_tip_unsplit_through_retry_restart_and_repair(self):
        suite = '[ -z "$AK_SHARD" ] || exit 0; ' + NAMED.replace("[ -f broken.txt ]", '! grep -qx 100 price.txt')
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n", "price.txt": "100\n"})
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        times = self.root / "times.log"
        times.write_text("PASS  t_fine (999s)\n")
        suite_times.keep(self.repo, times)
        proven(self.repo, self.turn.name, suite)
        self._whole_pass(suite, seconds=90)
        history.start_run("price", repo=self.repo)
        self.merge("price", **{"price.txt": "99\n"})
        history.update_run("price", merge_sha=self.base)
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        now = [time.time()]
        with (patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(delivery_latency, "TARGETS", (300, 90)),
              patch.object(land.time, "time", side_effect=lambda: now[0]),
              patch.object(verification_result, "suite_pass", wraps=verification_result.suite_pass) as reader):
            land.check_line(self.turn)
            self.assertEqual(reader.call_count, 1)
            self.assertEqual(self._tip_rows("price"), [(suite, 1)] * 2)
            self.assertEqual(self.owed(), ["price"])
            self.assertTrue(land._red(self.turn, tree)[1]["probe"]["whole"])
            land._code.cache_clear()    # retry across a process restart keeps the unsplit strategy
            for step in range(1, len(turns.TRANSIENT_BACKOFF) + 1):
                now[0] += turns.transient_delay(step) + 1
                land.check_line(self.turn)
            self.assertEqual(reader.call_count, 1)
            self.assertEqual(len(self.prepared), 1)
            self.assertEqual(self.owed(), ["price"])
            self.assertEqual(self._tip_rows("price"), [(suite, 1)] * (2 * (len(turns.TRANSIENT_BACKOFF) + 1)))
            history.start_run("repair-price", repo=self.repo)
            self.merge("repair-price", **{"price.txt": "100\n"})
            history.update_run("repair-price", merge_sha=self.base)
            land.check_line(self.turn)
            self.assertEqual(reader.call_count, 2)
        self.assertEqual(self._tip_rows("repair-price"), [(suite, 0)])
        self.assertEqual(self.owed(), [])
        self.assertEqual(land.passed(self.turn, run.git(self.repo, "rev-parse", "HEAD^{tree}"))["unsplit"], [suite])

    def test_a_tip_splits_without_matching_short_whole_proof_before_the_oldest_debt(self):
        suite = '[ -z "$AK_SHARD" ] || exit 0; ' + NAMED
        other = self.root / "other-repo"
        run.git(self.root, "init", str(other))
        run.git(other, "-c", "user.name=acme", "-c", "user.email=acme@localhost", "commit", "--allow-empty", "-m", "init")
        for case in ("unproven", "split", "long", "other-line", "other-command", "other-repo", "after-debt"):
            with self.subTest(case):
                self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n", "case.txt": f"{case}\n"})
                self.base = run.git(self.repo, "rev-parse", "HEAD")
                history.path().unlink(missing_ok=True)
                self.turn.with_suffix(".green").unlink(missing_ok=True)
                if case == "split":
                    proven(self.repo, self.turn.name, suite)
                elif case == "long":
                    self._whole_pass(suite, seconds=min(delivery_latency.TARGETS) + 1, name=f"g-{case}")
                elif case == "other-line":
                    self._whole_pass(suite, seconds=1, name=f"g-{case}", line="other")
                elif case == "other-command":
                    self._whole_pass(suite + " # other", seconds=1, name=f"g-{case}")
                elif case == "other-repo":
                    self._whole_pass(suite, seconds=1, name=f"g-{case}", repo=other)
                name = f"price-{case}"
                history.start_run(name, repo=self.repo)
                self.merge(name, **{"broken.txt": "bad\n"})
                history.update_run(name, merge_sha=self.base)
                if case == "after-debt":
                    self._whole_pass(suite, seconds=1, name=f"g-{case}")
                with patch.object(gate, "derived_heavy_limit", return_value=2):
                    land.check_line(self.turn)
                rows = self._tip_rows(name)
                self.assertEqual(sorted(rows), [(f"AK_SHARD={k}/2 {suite}", 0) for k in (1, 2)])
                self.assertEqual(self.owed(), [])

    def test_a_paused_split_red_keeps_its_split_strategy_despite_a_short_whole_pass(self):
        suite = '[ -z "$AK_SHARD" ] || exit 0; ' + NAMED
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        self._whole_pass(suite, seconds=1)
        history.start_run("price", repo=self.repo)
        self.merge("price", **{"broken.txt": "bad\n"})
        history.update_run("price", merge_sha=self.base)
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        land.note(self.turn, [], "price", red={tree: {
            "probe": {"command": suite, "piece": "", "check": f"{suite}  # once", "sha": self.base, "text": "fail"},
            "at": 0, "probes": 1}})
        with (patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(turns, "transient_delay", return_value=0)):
            land.check_line(self.turn)
        self.assertEqual(sorted(self._tip_rows("price")), [(f"AK_SHARD={k}/2 {suite}", 0) for k in (1, 2)])
        self.assertEqual(self.owed(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
