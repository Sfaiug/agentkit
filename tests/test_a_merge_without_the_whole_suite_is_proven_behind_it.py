"""A merge made ahead of the whole suite (`behind` beside its `land`) is proven behind it.

It lands on whatever tree its clean rebase gives, and the target's whole suite runs on its tip
when no member waits or, once overdue, in turns with ordinary members.  Offline: real Git
and suites in an acme sandbox, with fake wakes, repair launches and GitHub.
"""

from contextlib import closing
import json
import os
import shutil
import unittest
from unittest.mock import patch

import test_a_green_delivery_takes_its_turn_without_a_poll as deliveries
import test_lander as fixture
import test_lander_red_main as red_main
from test_a_red_is_narrowed_by_its_failed_tests import NAMED
from test_landing_red_on_the_tip_pauses import NAMING
from agentkit import (behind, deliver, gate, gitcall, handback, history, land, landing_history, orch,
                      record, run, status, suite_times, turns, verification_result, watch)

START = land.start_line     # the fixture fakes it
SUITE = red_main.SUITE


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

    def test_a_passed_stack_proves_the_merges_before_it_once_its_last_member_has_landed(self):
        self.merge("fix-a")
        stack = [self.member(f"member-{n}", joined=n, **{f"{n}.txt": "x\n"}) for n in (2, 3)]
        with patch.object(gate, "whole_checks_that_fit", return_value=1):   # one check covers both
            land.check_line(self.turn)
        self.land(stack[0])
        self.assertEqual(self.unproven(), ["fix-a"])    # its tree was only covered
        self.land(stack[1])
        self.late()
        self.merge("fix-b")
        self.member("later", joined=4, **{"later.txt": "x\n"})
        self.assertEqual(self.led(), "later")
        with patch.object(land, "_code", return_value="d" * 40):    # ak updates: no evidence answers
            self.assertEqual(self.unproven(), ["fix-b"])

    def test_the_oldest_merges_own_commit_that_passed_proves_it(self):
        self.merge("fix-a")
        land.note(self.turn, [run.git(self.repo, "rev-parse", "HEAD^{tree}")], "earlier", checks=[SUITE])
        self.late()
        self.merge("fix-b")
        self.member("later", joined=2, **{"later.txt": "x\n"})
        self.assertEqual((self.led(), self.unproven()), ("later", ["fix-b"]))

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
            with self.subTest(name), patch.object(land, "_check", side_effect=AssertionError("checked again")):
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
        shutil.rmtree(self.merge("fix-b"))
        waiting = self.member("fix-c", joined=2, **{"c.txt": "c\n"})
        land.check_line(self.turn)
        self.assertIn("land", record.read_state(waiting)["waiting_on"])
        self.assertEqual((len(self.checks), self.owed()), (1, ["fix-a", "fix-b"]))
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
            "attempts": [1, 2]}))
        self.assertEqual((len(self.prepared), self.owed()), (1, ["fix-a", "fix-b"]))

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
              patch.object(gate, "fits_whole", return_value=False),
              patch.object(gate, "green_seconds", return_value=100),
              patch.object(land.time, "time", side_effect=lambda: now[0])):
            self.merge("fix-b")
            land.check_line(self.turn)
            self.assertEqual((self.checks, self.owed()), ([], ["fix-a", "fix-b"]))
            now[0] = since + 301
            land.check_line(self.turn)
        self.assertEqual((len(self.checks), self.owed()), (1, []))

    def overdue(self, **files):
        self.merge("fix-a", **files)
        self.late()

    def late(self):
        late = behind.owed(self.turn)[0]["at"] + land.BATCH
        self.stack.enter_context(patch.object(land.time, "time", side_effect=lambda: late))

    def led(self):
        """What the next pass checks first: a run's name, or `tip`."""
        before = len(self.checks)
        land.check_line(self.turn)
        directory, _, kind, _ = self.checks[before][2]["checked"]
        return "tip" if kind == "tip" else directory.name

    def rejoin(self, directory, **marks):
        with record.record(directory) as state:
            state["waiting_on"] = {"line": self.turn.name, "joined": 2}
            state.update(marks)
        self.advance(**{"moved.txt": f"{len(self.checks)}\n"})

    def defer_tip(self):
        with patch.object(land, "_waits_for_company", return_value=True) as wait:
            land.check_line(self.turn)
        self.assertEqual(wait.call_args.args[2][0][0].name, "fix-a")
        self.assertEqual(self.owed(), ["fix-a"])

    def test_a_saved_pass_gets_its_verdict_before_an_overdue_tip(self):
        self.overdue()
        waiting = self.member("fix-b", joined=2, **{"b.txt": "b\n"})
        with (patch.object(land.time, "time", return_value=land.time.time() - 1),
              patch.object(record, "record", side_effect=KeyboardInterrupt)):
            self.assertRaises(KeyboardInterrupt, land.check_line, self.turn)
        self.assertNotIn("land", self.wait(waiting))
        land.check_line(self.turn)
        self.assertIn("land", self.wait(waiting))
        self.assertEqual((len(self.checks), self.owed()), (1, ["fix-a"]))

    def test_a_saved_red_published_before_the_tip_cannot_answer_a_rejoining_member(self):
        self.overdue(**{"AGENTS.md": f"---\ntests: {NAMED}\n---\n"})
        self.member("fix-b", joined=2, **{"b.txt": "b\n"})
        blamed = self.member("fix-c", joined=3, **{"broken.txt": "c\n"})
        self.member("fix-d", joined=4, **{"d.txt": "d\n"})
        with (patch.object(land.time, "time", return_value=land.time.time() - 1),
              patch.object(gate, "whole_checks_that_fit", return_value=3),
              patch.object(land, "_check_tests", side_effect=KeyboardInterrupt)):
            self.assertRaises(KeyboardInterrupt, land.check_line, self.turn)
        land.check_line(self.turn)
        self.assertIn("fix", self.wait(blamed))
        self.assertEqual((self.owed(), land._trees(self.turn, "red_stacks")[1]), ([], {}))

    def test_a_tip_killed_mid_pass_keeps_its_debt_and_the_displaced_members_turn(self):
        self.overdue()
        waiting = self.member("fix-b", joined=2, **{"b.txt": "b\n"})
        keep = land._keep_passes
        with (patch.object(land, "_keep_passes",
                           side_effect=lambda turn, data: "started" in data and keep(turn, data)),
              patch.object(land, "_check", side_effect=KeyboardInterrupt)):
            self.assertRaises(KeyboardInterrupt, land.check_line, self.turn)
        self.assertEqual(self.owed(), ["fix-a"])
        repair = self.member("fix-tax", joined=3, **{"tax.txt": "tax\n"})
        with record.record(repair) as state:
            state.update(first=True, repair={"flaky": 1}, followup={"run": "fix-a"})
        self.assertEqual(self.led(), "fix-tax")     # a killed pass halves the batch
        self.assertNotIn("land", self.wait(waiting))
        with record.record(repair) as state:
            state["state"] = "stopped"
        self.assertEqual(self.led(), "fix-b")
        self.assertIn("land", self.wait(waiting))
        self.rejoin(waiting)
        with patch.object(self, "gate_run", return_value=(False, "cut off")):
            self.assertEqual(self.led(), "tip")
        self.assertEqual(self.owed(), ["fix-a"])
        self.assertNotIn("land", self.wait(waiting))
        self.rejoin(waiting)
        self.assertEqual(self.led(), "fix-b")

    def test_a_member_held_for_company_keeps_its_turn(self):
        self.overdue()
        self.member("fix-b", joined=land.time.time(), **{"b.txt": "b\n"})
        self.defer_tip()
        with patch.object(land, "_waits_for_company", return_value=True):
            land.check_line(self.turn)
        self.assertEqual(self.checks, [])
        self.assertEqual(self.led(), "fix-b")

    def test_a_flaky_repair_still_leads_on_repeat_as_do_first_and_install_work(self):
        self.overdue()
        repair = self.member("fix-tax", joined=2, **{"tax.txt": "tax\n"})
        for marks in ({"first": True, "repair": {"flaky": 1}, "followup": {"run": "fix-a"}},
                      {}, {"repair": None}):
            self.rejoin(repair, **marks)
            self.assertEqual(self.led(), "fix-tax")
        self.rejoin(repair, first=False)
        with patch.object(land.update, "first_place", return_value=True):
            self.assertEqual(self.led(), "fix-tax")
        self.rejoin(repair)
        self.assertEqual(self.led(), "tip")

    def test_a_member_that_cannot_stack_on_another_keeps_its_turn(self):
        self.overdue()
        waiting = self.member("fix-b", joined=3, **{"same.txt": "mine\n"})
        self.defer_tip()
        earlier = self.member("fix-c", joined=2, **{"same.txt": "theirs\n"})
        self.assertEqual(self.led(), "fix-c")
        self.assertTrue(land.unchecked(self.wait(waiting)))
        with record.record(earlier) as state:
            state["state"] = "stopped"
        self.assertEqual(self.led(), "fix-b")

    def test_a_replacement_does_not_inherit_the_departed_members_turn(self):
        self.overdue()
        old = self.member("fix-b", joined=2, **{"b.txt": "b\n"})
        self.defer_tip()
        with record.record(old) as state:
            state["state"] = "stopped"
        self.member("fix-c", joined=3, **{"c.txt": "c\n"})
        self.assertEqual((self.led(), self.owed(), self.led()), ("tip", [], "fix-c"))

    def test_a_narrowing_takes_the_turn_of_only_the_members_it_checks(self):
        self.overdue(**{"AGENTS.md": f"---\ntests: {NAMED}\n---\n"})
        self.member("fix-b", joined=3, **{"b.txt": "b\n"})
        self.defer_tip()
        waiting = land.passes(self.turn)
        urgent = self.member("urgent", joined=2, **{"fast.txt": "f\n"})
        with record.record(urgent) as state:
            state["first"] = True
        self.member("fix-c", joined=4, **{"broken.txt": "c\n"})
        with patch.object(gate, "derived_heavy_limit", return_value=1):
            with patch.object(land, "_first_holding", side_effect=KeyboardInterrupt):
                self.assertRaises(KeyboardInterrupt, land.check_line, self.turn)
            for ran in (0, 1):     # the red kept, only its narrowing runs
                land._keep_passes(self.turn, waiting)
                with (patch.object(land, "_first_holding", return_value=ran),
                      patch.object(land, "_check_tests", side_effect=KeyboardInterrupt)):
                    self.assertRaises(KeyboardInterrupt, land.check_line, self.turn)
                self.assertEqual("yielded" in land.passes(self.turn), ran == 0)

    def test_a_conflict_verdict_without_a_check_is_a_members_turn(self):
        self.overdue()
        waiting = self.member("fix-b", joined=2, **{"same.txt": "mine\n"})
        self.defer_tip()
        self.advance(**{"same.txt": "theirs\n"})
        land.check_line(self.turn)
        self.assertTrue(self.wait(waiting)["fix"]["conflict"])
        self.assertNotIn("yielded", land.passes(self.turn))
        self.member("fix-c", joined=3, **{"c.txt": "c\n"})
        self.assertEqual((self.led(), self.owed()), ("tip", []))

    def test_a_batch_cut_short_delivers_before_the_overdue_tip_is_checked(self):
        self.overdue()
        head = self.member("head", joined=2, **{"head.txt": "h\n"})
        with record.record(head) as state:
            state["waiting_on"].update(land="1" * 40, tested="2" * 40)
        self.member("fix-b", joined=3, **{"b.txt": "b\n"})
        land.check_line(self.turn)
        self.assertEqual((self.checks, self.owed()), ([], ["fix-a"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
