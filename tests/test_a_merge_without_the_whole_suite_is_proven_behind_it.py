"""A merge made ahead of the whole suite (`behind` beside its `land`) is proven behind it.

It lands on whatever tree its clean rebase gives.  A stack of the line that passes the whole suite
proves it too once it lands, and with no member to check the suite runs on the target's tip.  Offline: real Git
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
        ahead = lp.state["waiting_on"].get("behind")

        def merge():
            head = lp.state["delivery_sha"] = run.git(self.repo, "rev-parse", "HEAD")
            tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
            if ahead:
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

    def mending(self, name, joined):
        """A member whose change removes what broke main."""
        directory = self.member(name, joined=joined, **{f"{name}.txt": "b\n"})
        run.git(self.repo, "checkout", f"ak/{name}")
        run.git(self.repo, "rm", "broken.txt")
        self.commit("mends main")
        head = run.commit_identity(self.repo)
        run.git(self.repo, "checkout", "main")
        with record.record(directory) as state:
            state["review"].update(head, passed_head_sha=head["head_sha"])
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

    def test_a_merge_cut_off_unrecorded_is_owed_and_only_a_tip_its_suite_passed_settles_unrun(self):
        self.assertTrue(record.read_state(self.merge("fix-a", upstreamed=True))["on_target"])
        tree = run.git(self.repo, "rev-parse", "origin/main^{tree}")
        land.note(self.turn, [tree], "earlier", checks=["true"])
        with patch.object(land, "_check", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                land.check_line(self.turn)
            self.assertEqual(self.owed(), ["fix-a"])    # killed, it loses nothing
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

    def test_a_stack_that_passes_settles_the_merges_its_target_held_as_it_lands_and_a_red_one_none(self):
        self.merge("fix-a")
        red = self.member("fix-c", joined=2, **{"broken.txt": "c\n"})
        land.check_line(self.turn)
        self.assertIn("fix", self.wait(red))
        self.assertEqual(self.owed(), ["fix-a"])
        waiting, check, before = self.member("fix-d", joined=3, **{"d.txt": "d\n"}), self.gate_run, len(self.checks)
        self.merge("fix-b")
        # A narrow clone, whose own fetch would leave the target before that merge.
        run.git(self.repo, "config", "remote.origin.fetch", "+refs/heads/ak/*:refs/remotes/origin/ak/*")
        run.git(self.repo, "update-ref", "refs/remotes/origin/main", "origin/main~1")

        def merging(cmds, cwd, *args, **kw):
            self.assertTrue((cwd / "fix-b.txt").is_file())
            self.merge("fix-e")
            return check(cmds, cwd, *args, **kw)
        with patch.object(self, "gate_run", merging):
            land.check_line(self.turn)
        self.assertIn("land", self.wait(waiting))
        self.assertEqual((len(self.checks) - before, self.owed()), (1, ["fix-a", "fix-b", "fix-e"]))
        # The target moved under it, so it merges ahead too, and owes the suite its own tree.
        lp = self.delivering(waiting, [])

        def deliver_it():
            run.git(self.repo, "push", "origin", "HEAD:main")
            lp.state["delivery_sha"] = run.git(self.repo, "rev-parse", "HEAD")
            return deliver.merged(lp, "https://github.com/acme/widget/pull/7", "squash", "origin/main")

        def integrate(lp, upstream, *, tip=None):
            run.git(self.repo, "rebase", tip)
            lp.state["review"].update(run.commit_identity(self.repo))
            lp.state["target_sha"] = tip
            return True
        with (patch.object(gitcall, "gh", return_value=(1, "no GitHub here")),
              patch.object(deliver, "_merges_ahead", return_value=(True, "")),
              patch.object(deliver, "require_review_pass"),
              patch.object(deliver.roundloop, "current_review", return_value=True),
              patch.object(deliver.roundloop, "integrate", side_effect=integrate)):
            self.assertTrue(deliver.join_line(lp, "origin/main", deliver_it))
        self.assertEqual(self.owed(), ["fix-e", "fix-d"])

    def test_a_stack_that_mends_its_target_settles_nothing_until_it_lands(self):
        for during in (None, True, False):      # stopped: never, during its check, after it
            with self.subTest(during=during):
                name = f"{during}".lower()
                broke = self.merge(f"breaks-{name}", **{"broken.txt": "broken\n"})
                mends = self.mending(f"mends-{name}", joined=2)
                check = self.gate_run

                def stop():
                    with record.record(mends) as state:
                        state["state"] = "stopped"

                def checking(*args, **kw):
                    if during:
                        stop()
                    return check(*args, **kw)
                with patch.object(self, "gate_run", checking):
                    land.check_line(self.turn)
                self.assertEqual(self.owed(), [broke.name])
                checks = len(self.checks)
                if during is None:
                    land.check_line(self.turn)      # it lands soon: the tip needs no suite
                    self.assertEqual(len(self.checks), checks)
                    self.land(mends)
                    self.assertEqual(self.owed(), [])
                    continue
                stop()
                land.check_line(self.turn)
                self.assertEqual(self.owed(), [broke.name])
                self.assertTrue(land._trees(self.turn, "red")[1])
                # Main is mended from outside for the next case.
                run.git(self.repo, "rm", "broken.txt")
                self.commit(f"mended after {name}")
                run.git(self.repo, "push", "origin", "main")
                self.base = run.git(self.repo, "rev-parse", "HEAD")
                land.check_line(self.turn)
                self.assertEqual(self.owed(), [])

    def test_a_member_a_later_stacks_check_covered_settles_nothing_as_it_lands(self):
        self.merge("fix-a", **{"broken.txt": "broken\n"})
        first, second = (self.member(name, joined=joined, **{f"{name}.txt": "b\n"})
                         for joined, name in enumerate(("fix-b", "fix-c"), 2))
        mends = self.mending("fix-d", joined=4)
        with patch.object(gate, "whole_checks_that_fit", return_value=1):
            land.check_line(self.turn)
            self.assertIn("tested", self.wait(second))
            self.land(first)
            land.check_line(self.turn)      # as that delivery's end starts it, the others parked
            self.land(second)
            with record.record(mends) as state:
                state["state"] = "stopped"
            self.assertEqual(self.owed(), ["fix-a"])
            land.check_line(self.turn)
        self.assertTrue(land._trees(self.turn, "red")[1])

    def test_the_newest_run_left_carries_the_tips_check(self):
        self.merge("fix-a")
        shutil.rmtree(self.merge("fix-b"))
        land.check_line(self.turn)
        self.assertEqual((self.checks[0][2]["checked"][0].name, self.owed()), ("fix-a", []))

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
            waiting = self.member("fix-c", joined=now[0], **{"c.txt": "c\n"})      # as overdue as they are
            now[0] = since + 301
            land.check_line(self.turn)
            self.assertIn("land", self.wait(waiting))
            self.member("fix-d", joined=now[0], **{"d.txt": "d\n"})
            land.check_line(self.turn)      # what lands soon proves them: this one waits anew
            self.assertEqual(len(self.checks), 1)
            self.land(waiting)
        self.assertEqual(self.owed(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
