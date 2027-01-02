"""A member alone stops at its first confirmed failure. With company on a line that merges
ahead of the suite, every piece runs and the survivors land from that check.

Black-box: `AK_BIN` checks a landing line through tests/fixtures/akline.py on a host whose
readings (AK_HOST_READINGS) fit two pieces, so the suite holds two heavy-suite turns and is cut
in four, piece k/4 running test `k`, which marks its start in the project's Git storage.  Test 1
fails on the first member's tree once test 2 has started, alone too, and passes on the target's
tip; test 2 holds its turn until tests 3 and 4 have run, or until the test here releases it.  The
test takes a turn as another suite would: a non-blocking flock on one of the host's slot files.
"""

import fcntl
import hashlib
import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akline import Line, RUNNER, SUITE, rules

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
        done = self.home.ak("run", "--lander", self.line.line, timeout=600,
                            env={"AK_HOST_READINGS": READINGS})
        self.assertEqual(done.code, 0, done.out + done.err)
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
