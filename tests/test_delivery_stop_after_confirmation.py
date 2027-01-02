"""A member alone stops at its first confirmed failure. With company on a line that merges
ahead of the suite, every piece runs and the survivors land from that check.

Black-box: `AK_BIN` checks a landing line through tests/fixtures/akline.py on a host whose
readings (AK_HOST_READINGS) fit two pieces, so the suite holds two heavy-suite turns and is cut
in four, piece k/4 running test `k`, which marks its start in the project's Git storage.  Test 1
fails on the first member's tree once test 2 has started, alone too, and passes on the target's
tip; test 2 holds its turn until tests 3 and 4 have run, or until the test here releases it.  The
test takes a turn as another suite would: a non-blocking flock on one of the host's slot files.
"""

from contextlib import closing
import fcntl
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akline import Line, RUNNER, SUITE, rules, started

READINGS = json.dumps({"cpus": 64, "free_mb": 1100, "mem_total_mb": 1100})
RAN = ('storage=$(git rev-parse --git-common-dir)\ntouch "$storage/ran-$(basename "$0")"\n'
       'if [ -f last.txt ] && [ ! -f api.txt ]; then basename "$0" >>"$storage/rebuilt"; fi\n')
RUNNER = RUNNER.replace("ls t", "ls t/*").replace('"t/$t"', '"$t"').replace(
    'sh "$t" "$@" ||', 'sh "$t" "$@" && echo "PASS  $t (0.1s)" ||')
TESTS = {"AGENTS.md": rules(SUITE).replace("health:", "users: none\nhealth:"), "suite.sh": RUNNER,
         "t/1": RAN + 'until [ -e "$storage/ran-2" ]; do sleep 0.1; done\ntest ! -f api.txt\n',
         "t/2": RAN + 'if [ -f flaky.txt ]; then echo ./t/2::case_1 >>"$AK_FLAKY"; exit 0; fi\n'
                      'test ! -f old.txt || exit 1\n'
                      'until [ -e "$storage/release" ] || { [ -e "$storage/ran-3" ] &&\n'
                      '[ -e "$storage/ran-4" ]; }; do sleep 0.1; done\n',
         "t/3": RAN, "t/4": RAN + 'git rev-parse HEAD^{tree} >"$storage/tested"\n'
                                  'while [ -f last.txt ] && [ ! -e "$storage/release" ]; do sleep 0.1; done\n'}


class AConfirmedRedStartsNoWaitingPiece(unittest.TestCase):
    # all tests in its first piece, which ends at the first failure
    stops_early = RUNNER.replace("code=1; }", "exit 1; }").replace(
        '[ $((i % n + 1)) = "$k" ]', '[ "$k" = 1 ]')

    def setUp(self):
        self.line = Line(TESTS)
        self.addCleanup(self.line.close)
        self.home = self.line.home
        project = hashlib.sha256(bytes(self.line.rig.path.resolve())).hexdigest()[:12]
        times = {t: 0.001 for t in TESTS if t.startswith("t/")}
        # Each was timed only as some other version: a check still owes it a run.
        self.home.write(f".agentkit/state/test-times-{project}.json",
                        {**times, "": {t: {"0" * 40: took} for t, took in times.items()}})
        self.home.env.pop("AK_MAX_RUNS")     # heavy suite turns, which it turns off

    def started(self):
        return [run[1] for run in self.line.runs() if run[0] == "piece"]

    def given_back(self):
        """Whether one of the host's heavy-suite turns is free, taken and let go at once."""
        for path in (self.home.path / ".agentkit" / "runs").glob(".heavy-*.lock"):
            with path.open("a") as slot:
                try:
                    fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                return True
        return False

    def until(self, lander, check, what):
        deadline = time.monotonic() + 300
        while not check():
            self.assertIsNone(lander.poll(), self.home.log("spawn-1.err").read_text())
            self.assertLess(time.monotonic(), deadline, f"never {what}")
            time.sleep(0.1)

    def test_a_check_with_company_runs_every_piece_and_lands_all_but_the_culprit(self):
        self.line.member({"first.txt": "x\n"})
        self.line.member({"api.txt": "x\n"})
        self.line.member({"last.txt": "x\n"})
        self.line.member({"api.txt": "conflicts only with the culprit\n"})
        lander = self.home.spawn("run", "--lander", self.line.line,
                                 env={"AK_HOST_READINGS": READINGS})
        storage = self.line.rig.path / ".git"
        self.until(lander, (storage / "tested").exists, "piece 4 started")
        self.line.rig.commit({"other.txt": "target moved\n"})
        (storage / "release").touch()
        self.assertEqual(lander.wait(timeout=300), 0, self.home.log("spawn-1.err").read_text())
        self.assertEqual(sorted(self.started()), ["1/4", "2/4", "3/4", "4/4"])
        self.assertEqual(self.line.verdict(2)["fix"]["tests"], ["t/1"])
        self.assertFalse({"land", "fix"} & self.line.verdict(4).keys())
        self.assertEqual((storage / "rebuilt").read_text(), "1\n")
        tested = (storage / "tested").read_text().strip()
        receipts = (self.line.members[0].parent / self.line.line).with_suffix(".green")
        trees = json.loads(receipts.read_text())["trees"]
        self.assertNotIn(tested, trees)
        for n in (1, 3):
            wait = self.line.verdict(n)
            self.assertTrue(wait["behind"])
            self.assertEqual(wait["tested"], tested)
            self.assertEqual(trees[wait["land"]]["tested"], tested)
            self.assertNotIn("delivery", trees[wait["land"]])
        self.assertEqual(self.line.verdict(3)["after"], {"fix-1": self.line.verdict(1)["land"]})

    def test_a_full_check_outlives_its_pass_where_one_ahead_does_not_land(self):
        (self.line.rig.path / ".git" / "release").touch()
        for name in ("flaky", "fixed", "once", "third"):
            self.line.member({f"{name}.txt": "x"})
        task = self.line.members[2] / "task.md"
        task.write_text(task.read_text().replace("\ntrue\n", "\ntrue # once\n"))
        runs = [member / "run.json" for member in self.line.members]
        waiting = [run.read_text() for run in runs]
        self.assertEqual(self.line.land().code, 0)
        ran = self.line.runs()
        runs[0].write_text(waiting[0].replace('"waiting"', '"stopped"'))
        runs[1].write_text(waiting[1].replace('"passed_head_sha": "', '"reviewed_head_sha": "fixed since'))
        for n in (2, 3):
            runs[n].write_text(waiting[n])
        self.assertEqual(self.line.land().code, 0)
        self.assertTrue(self.line.verdict(4)["behind"])
        self.assertFalse({"land", "fix"} & {key for n in (2, 3) for key in self.line.verdict(n)})
        self.assertEqual(self.line.runs(), [*ran, ("alone", "")])     # just the test that was flaky
        self.line.rig.commit({"AGENTS.md": rules(SUITE)})     # nothing merges ahead of the suite any more
        runs[3].write_text(waiting[3])
        self.assertEqual(self.line.land().code, 0)
        self.assertEqual((self.line.whole(), self.line.verdict(4).get("behind")), (2, None))

    def gained(self, test, timed):
        (self.line.rig.path / ".git" / "release").touch()
        for name in ("leaves", "breaks-it", "fine"):
            self.line.member({f"{name}.txt": "x"})
        runs = [member / "run.json" for member in self.line.members]
        waiting = [run.read_text() for run in runs]
        self.assertEqual(self.line.land().code, 0)
        for run, text in zip(runs, (waiting[0].replace('"waiting"', '"stopped"'), *waiting[1:])):
            run.write_text(text)
        self.line.rig.commit({test: RAN + "test ! -f breaks-it.txt\n"})
        record, = (self.home.path / ".agentkit/state").glob("test-times-*.json")
        record.write_text(json.dumps({**json.loads(record.read_text()), **timed}))
        self.assertEqual(self.line.land().code, 0)
        self.assertEqual(self.line.verdict(2)["fix"]["tests"], [test])
        self.assertIn("land", self.line.verdict(3))

    def test_a_test_the_target_gained_and_timed_since_runs_with_what_a_full_check_proved(self):
        self.gained("t/5", {"t/5": 0.001})

    def test_a_test_file_the_target_gained_since_runs_before_anything_timed_it(self):
        self.gained("t/test_gained", {})

    def test_a_change_behind_one_that_rewrites_the_suite_goes_on_from_the_same_full_check(self):
        for marker in ("ran-2", "release"):
            (self.line.rig.path / ".git" / marker).touch()
        self.line.member({"first.txt": "x"})
        self.line.member({"AGENTS.md": TESTS["AGENTS.md"].replace(SUITE, "sh quick.sh"), "quick.sh": "true\n",
                          "api.txt": "bad"})
        self.line.member({"third.txt": "x"})
        runs = [member / "run.json" for member in self.line.members]
        waiting = [run.read_text() for run in runs]
        self.assertEqual(self.line.land().code, 0)
        self.assertEqual(self.line.verdict(2)["fix"]["tests"], ["t/1"])
        self.assertTrue(all(self.line.verdict(n).get("behind") for n in (1, 3)))
        runs[0].write_text(waiting[0].replace('"waiting"', '"stopped"'))
        runs[2].write_text(waiting[2])
        self.assertEqual(self.line.land().code, 0)
        self.assertTrue(self.line.verdict(3).get("behind"))
        self.assertEqual(self.line.whole(), 1)

    def test_a_full_check_answers_nobody_again_whose_own_delivery_came_back(self):
        (self.line.rig.path / ".git" / "release").touch()
        for name in ("leaves", "comes-back", "behind-it"):
            self.line.member({f"{name}.txt": "x"})
        runs = [member / "run.json" for member in self.line.members]
        waiting = [run.read_text() for run in runs]
        self.assertEqual(self.line.land().code, 0)
        kept = [(self.line.members[0].parent / self.line.line).with_suffix(end) for end in (".checked", ".green")]
        kept[0].write_text(json.dumps({**json.loads(kept[0].read_text()), "code": "0" * 40}))
        waiting[0] = waiting[0].replace('"waiting"', '"stopped"')
        for again in ([2, 3], [3], []):     # each pass, those ahead left or came back with nobody ahead of them
            for run, text in zip(runs, waiting):
                run.write_text(text)
            self.assertEqual(self.line.land().code, 0)
            self.assertEqual([n for n in (2, 3) if self.line.verdict(n).get("behind")], again)
            if again:
                checked, receipts = (json.loads(path.read_text()) for path in kept)
                entry = receipts["trees"][self.line.verdict(3)["land"]]
                self.assertEqual((entry["at"], entry["code"]), (checked["at"], "0" * 40))
                self.assertEqual(self.line.whole(), 1)
        self.assertEqual((self.line.whole(), {"land"} <= self.line.verdict(2).keys()), (2, True))

    def test_a_full_check_outlives_its_pass_where_the_target_failed_it(self):
        storage = self.line.rig.path / ".git"
        self.line.rig.commit({"api.txt": "broken\n"})
        for name in ("first", "last"):
            self.line.member({f"{name}.txt": "x"})
        lander = self.home.spawn("run", "--lander", self.line.line, env={"AK_HOST_READINGS": READINGS})
        self.until(lander, (storage / "tested").exists, "piece 4 started")
        self.line.rig.commit({"api.txt": None, "mended.txt": "x"})
        (storage / "release").touch()
        self.assertEqual(lander.wait(timeout=300), 0, self.home.log("spawn-1.err").read_text())
        self.assertFalse({"land", "fix"} & {key for n in (1, 2) for key in self.line.verdict(n)})
        self.assertEqual(self.line.land().code, 0)
        self.assertTrue(all(self.line.verdict(n)["behind"] for n in (1, 2)))
        self.assertEqual(self.line.whole(), 1, self.line.runs())

    def test_a_full_check_that_can_answer_nobody_left_makes_way(self):
        (self.line.rig.path / ".git" / "release").touch()
        for name in ("fixed", "gone"):
            self.line.member({f"{name}.txt": "x"})
        runs = [member / "run.json" for member in self.line.members]
        waiting = [json.loads(run.read_text()) for run in runs]
        self.assertEqual(self.line.land().code, 0)
        checked = (self.line.members[0].parent / self.line.line).with_suffix(".checked")
        self.assertTrue(checked.exists())
        for run, state, lost in zip(runs, waiting, ("passed_head_sha", "head_sha")):
            run.write_text(json.dumps({**state, "review": {**state["review"], lost: "0" * 40}}))
        self.assertEqual(self.line.land().code, 0)
        self.assertFalse(checked.exists())
        self.assertIn("land", self.line.verdict(1))

    def test_a_full_check_over_delivering_prefix_keeps_its_prefix_members(self):
        (self.line.rig.path / ".git" / "release").touch()

        def once(n):        # both owe the same command, each on its own
            task = self.line.members[n - 1] / "task.md"
            task.write_text(task.read_text().replace("\ntrue\n", "\ntrue # once\n"))

        for name in ("first", "plain", "once"):
            self.line.member({f"{name}.txt": "x"})
        once(3)
        waiting = [(m / "run.json").read_text() for m in self.line.members]
        self.assertEqual(self.line.land().code, 0)
        for name in ("fourth", "fifth"):
            self.line.member({f"{name}.txt": "x"})
        once(4)
        waiting += [(m / "run.json").read_text() for m in self.line.members[3:]]
        self.assertEqual(self.line.land().code, 0)
        self.assertEqual(set(self.line.verdict(5)["after"]), {"fix-1", "fix-2", "fix-3", "fix-4"})
        waiting[0] = waiting[0].replace('"waiting"', '"stopped"')
        for member, text in zip(self.line.members, waiting):
            (member / "run.json").write_text(text)
        before = self.line.whole()
        self.assertEqual(self.line.land().code, 0)
        self.assertEqual([n for n in (2, 3, 4, 5) if self.line.verdict(n).get("behind")], [2, 5])
        self.assertFalse({"land", "fix"} & {key for n in (3, 4) for key in self.line.verdict(n)})
        self.assertEqual(self.line.whole(), before)

    def test_a_saved_full_check_never_covers_under_a_cached_red(self):
        storage = self.line.rig.path / ".git"
        (storage / "release").touch()
        self.line.rig.commit({"t/1": RAN + 'test ! -f second.txt || test ! -e "$storage/breaks"\n'})
        for name in ("first", "second", "third", "fourth"):
            self.line.member({f"{name}.txt": "x"})
        runs = [member / "run.json" for member in self.line.members]
        waiting = [run.read_text() for run in runs]
        self.assertEqual(self.line.land().code, 0)
        receipts = (self.line.members[0].parent / self.line.line).with_suffix(".green")
        checked = receipts.with_suffix(".checked")
        proof = checked.read_text()
        waiting[0] = waiting[0].replace('"waiting"', '"stopped"')
        for run, text in zip(runs, waiting):
            run.write_text(text)
        self.assertEqual(self.line.land().code, 0)
        data = json.loads(receipts.read_text())
        code = next(iter(data["trees"].values()))["code"]
        data["trees"].clear()
        data["red_stacks"] = {self.line.verdict(3)["land"]: {
            "at": time.time(), "checks": [SUITE], "code": code, "command": SUITE, "piece": "1/4",
            "tests": ["t/1"], "line": "red", "log": str(self.line.members[2] / "x.log")}}
        receipts.write_text(json.dumps(data))
        checked.write_text(proof)       # the same pass once more, red below its top by now
        (storage / "breaks").touch()
        for run, text in zip(runs, waiting):
            run.write_text(text)
        self.assertEqual(self.line.land().code, 0)
        self.assertEqual(self.line.verdict(2)["fix"]["tests"], ["t/1"])
        self.assertTrue(all(self.line.verdict(n).get("behind") for n in (3, 4)))
        self.assertEqual(self.line.whole(), 1)

    def test_an_answer_from_other_evidence_is_a_turn_of_the_saved_full_check_too(self):
        (self.line.rig.path / ".git" / "release").touch()
        self.line.member({"second.txt": "x"})
        second = self.line.members[0] / "run.json"
        waiting = second.read_text()
        self.assertEqual(self.line.land().code, 0)      # its own pass stays on record
        self.line.member({"first.txt": "x"})
        first = self.line.members[1] / "run.json"
        state = json.loads(first.read_text())
        state["waiting_on"]["joined"] = 0.5
        first.write_text(json.dumps(state))
        second.write_text(waiting)
        self.assertEqual(self.line.land().code, 0)
        self.assertIn("fix-2", self.line.verdict(1)["after"])
        first.write_text(json.dumps({**state, "state": "stopped"}))
        for moved in ({}, {"moved.txt": "x"}):     # answered by that pass, then back on a moved target
            if moved:
                self.line.rig.commit(moved)
            second.write_text(waiting)
            self.assertEqual(self.line.land().code, 0)
            self.assertEqual(self.line.verdict(1)["after"], {})
            self.assertNotIn("behind", self.line.verdict(1))

    def test_a_requeued_member_keeps_its_own_full_pass(self):
        (self.line.rig.path / ".git" / "release").touch()
        self.line.member({"first.txt": "x"})
        run = self.line.members[0] / "run.json"
        waiting = run.read_bytes()
        self.assertEqual(self.line.land().code, 0)
        first = self.line.verdict(1)
        receipts = (run.parent.parent / self.line.line).with_suffix(".green")
        tree = first["land"]
        receipt = json.loads(receipts.read_text())["trees"][tree]
        run.write_bytes(waiting)
        self.line.member({"api.txt": "bad"})
        self.line.member({"last.txt": "x"})
        self.assertEqual(self.line.land().code, 0)
        self.assertTrue(self.line.verdict(3)["behind"])
        self.assertEqual(self.line.verdict(1), first)
        self.assertEqual(json.loads(receipts.read_text())["trees"][tree], receipt)

    def second_culprit(self, first):
        self.line.member({"api.txt": "bad", **first})
        self.line.member({"old.txt": "bad"})
        self.line.member({"ok.txt": "good"})
        for marker in ("ran-2", "release"):
            (self.line.rig.path / ".git" / marker).touch()
        done = self.line.land()
        self.assertEqual(done.code, 0, done.out + done.err)
        for n in (1, 2):
            self.assertEqual(self.line.verdict(n)["fix"]["tests"], [f"t/{n}"])
        self.assertTrue(self.line.verdict(3)["behind"])
        self.assertEqual(self.line.whole(), 1, self.line.runs())

    def test_the_culprit_deleted_the_test_another_change_breaks(self):
        self.second_culprit({"t/2": None})

    def test_a_file_timed_as_passing_with_a_flaky_case_runs_again(self):
        self.second_culprit({"flaky.txt": "x"})

    def test_a_runner_that_stops_early_never_reached_the_second_failure(self):
        self.second_culprit({"suite.sh": self.stops_early})

    def test_a_test_that_wavers_in_company_sends_no_piece_whole_again(self):
        """Its runner stopped there, short of a test on no record yet: that one runs as well."""
        self.wavers("t/4", {"t/test_new": RAN})
        self.assertEqual(sorted(self.started()), ["1/4", "2/4", "3/4", "4/4"])
        self.assertTrue((self.line.rig.path / ".git" / "ran-test_new").exists())
        self.nothing_passed_whole()

    def nothing_passed_whole(self):
        """Each change may land on its own checks alone, and no record says its tree passed."""
        receipts = (self.line.members[0].parent / self.line.line).with_suffix(".green")
        self.assertFalse(receipts.exists() and json.loads(receipts.read_text())["trees"])
        self.assertFalse(receipts.with_suffix(".checked").exists())
        for n in (1, 2):
            verdict = self.line.verdict(n)
            self.assertEqual((verdict["behind"], "tested" in verdict), (True, False))
        with closing(sqlite3.connect(self.home.path / ".agentkit/history.db")) as db:
            self.assertEqual(db.execute("SELECT outcome FROM landing_decisions WHERE decision='check' "
                                        "AND run_id LIKE 'fix-%'").fetchall(), [("unanswered",)])

    def pass_over(self):
        """One pass of the lander on a host that checks these changes together."""
        done = self.home.ak("run", "--lander", self.line.line, timeout=600, env={"AK_HOST_READINGS": READINGS})
        self.assertEqual(done.code, 0, done.out + done.err)

    def needs_company(self, files={}, culprit={}, once=False):
        """A group that fails whole on the first member's tree, each of its tests passing run alone."""
        broken = RAN + 'test -n "$AK_ONLY" || test ! -f breaks.txt\n'
        with patch.dict(TESTS, {"suite.sh": self.stops_early, "t/4": broken, **files}):
            self.setUp()
        for marker in ("ran-2", "release"):
            (self.line.rig.path / ".git" / marker).touch()
        self.line.member({"breaks.txt": "x", **culprit})
        self.line.member({"ok.txt": "good"})
        if once:
            task = self.line.members[1] / "task.md"
            task.write_text(task.read_text().replace("\ntrue\n", "\ntrue # once\n"))
        started(self.home, "fix-1", "fix-2")
        self.pass_over()

    def whole_group_decided(self):
        self.assertEqual(self.line.verdict(1)["fix"]["piece"], "1/4")
        self.assertNotIn("land", self.line.verdict(1))
        self.assertNotIn("behind", self.line.verdict(2))
        self.assertIn("land", self.line.verdict(2))

    def test_a_group_that_passes_only_shortened_is_asked_whole_the_next_time(self):
        self.needs_company()
        self.nothing_passed_whole()
        for member in self.line.members:    # neither could land on its own checks (`deliver.rejoin_line`)
            state = json.loads((member / "run.json").read_text())
            state["waiting_on"] = {key: state["waiting_on"][key] for key in ("line", "joined")}
            (member / "run.json").write_text(json.dumps(state))
        self.pass_over()
        self.whole_group_decided()

    def test_a_group_goes_whole_again_where_anyone_may_need_the_whole_suite(self):
        real = {"AGENTS.md": TESTS["AGENTS.md"].replace("users: none", "users: real")}
        none = {"AGENTS.md": TESTS["AGENTS.md"]}
        for label, how in (("only the target has real users", {"files": real, "culprit": none}),
                           ("a change brings them", {"culprit": real}),
                           ("a change owes a command of its own", {"once": True})):
            with self.subTest(label):
                self.needs_company(**how)
                self.whole_group_decided()

    def test_nothing_is_checked_on_top_of_changes_no_whole_check_passed(self):
        self.needs_company()
        before = self.line.runs()
        self.line.member({"third.txt": "x"})
        self.pass_over()
        self.assertEqual(self.line.runs(), before)
        self.assertFalse({"land", "fix"} & self.line.verdict(3).keys())

    def test_a_test_on_no_record_that_wavers_sends_its_piece_whole_again(self):
        self.wavers("t/test_new", {})
        self.assertEqual(sorted(self.started()), ["1/4", "1/4", "2/4", "3/4", "4/4"])

    def wavers(self, test, files):
        storage = self.line.rig.path / ".git"
        for marker in ("ran-2", "release"):
            (storage / marker).touch()
        self.line.member({"suite.sh": self.stops_early, **files, test: RAN + (
            'test -e "$storage/wavered" || { touch "$storage/wavered"; exit 1; }\n')})
        self.line.member({"ok.txt": "good"})
        started(self.home, "fix-1", "fix-2")
        self.pass_over()
        for n in (1, 2):
            self.assertIn("land", self.line.verdict(n))

    def test_a_red_confirmed_alone_ends_the_pieces_started_and_starts_none_waiting(self):
        self.line.member({"api.txt": "x\n"})
        lander = self.home.spawn("run", "--lander", self.line.line,
                                 env={"AK_HOST_READINGS": READINGS})
        self.until(lander, lambda: ("alone", "") in self.line.runs(), "test 1 run alone")
        # A turn goes back to the host only once no piece waits to start: here while 2/4 runs.
        self.until(lander, self.given_back, "a turn given back")
        self.assertEqual(sorted(self.started()), ["1/4", "2/4"])
        (self.line.rig.path / ".git" / "release").touch()
        self.assertEqual(lander.wait(timeout=300), 0, self.home.log("spawn-1.err").read_text())
        fix = self.line.verdict(1)["fix"]
        self.assertEqual((fix["piece"], fix["tests"]), ("1/4", ["t/1"]), fix)
        # the member's two goes of test 1 alone, then the target tip's, which passes it
        self.assertEqual(self.line.runs()[2:], [("alone", "")] * 3)
        self.assertTrue((self.line.members[0] / "target-probe.log").exists())
        self.assertEqual(sorted(self.started()), ["1/4", "2/4"])
        text = Path(fix["log"]).read_text()
        self.assertIn("--- AK_SHARD=2/4 ---\n[exit 0]", text)
        self.assertIn("not finished, AK_SHARD=1/4's failed tests having failed again alone: "
                      "AK_SHARD=3/4 AK_SHARD=4/4", text)
        self.assertNotIn("--- AK_SHARD=3/4", text)

        self.line.member({"fix.txt": "x\n"})
        done = self.line.home.ak("run", "--lander", self.line.line, timeout=600,
                                 env={"AK_HOST_READINGS": READINGS})
        self.assertEqual(done.code, 0, done.err)
        self.assertIn("land", self.line.verdict(2))
        self.assertEqual(sorted(self.started()[2:]), ["1/4", "2/4", "3/4", "4/4"])


if __name__ == "__main__":
    unittest.main()
