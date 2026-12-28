"""A landing check whose red piece's named tests fail alone holds back the pieces still waiting
until those running have ended.  The tests failing alone then too, none starts, the target's tip
answers for the red, and a later member, on fresh inputs, runs every piece; passing, all start.

Black-box: `AK_BIN` checks a landing line through tests/fixtures/akline.py on a host whose
readings (AK_HOST_READINGS) fit two pieces, so the suite holds two heavy-suite turns and is cut
in four, piece k/4 running test `k`, which marks its start in the project's Git storage.  Test 1
fails on the first member's tree once test 2 has started, alone too, and passes on the target's
tip; test 2 holds its turn until tests 3 and 4 have run, or until the test here releases it.  The
test takes a turn as another suite would: a non-blocking flock on one of the host's slot files.
"""

import fcntl
import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akline import Line

READINGS = json.dumps({"cpus": 64, "free_mb": 1100, "mem_total_mb": 1100})
RAN = 'storage=$(git rev-parse --git-common-dir)\ntouch "$storage/ran-$(basename "$0")"\n'
TESTS = {"t/1": RAN + 'until [ -e "$storage/ran-2" ]; do sleep 0.1; done\ntest ! -f api.txt\n',
         "t/2": RAN + 'until [ -e "$storage/release" ] || { [ -e "$storage/ran-3" ] &&\n'
                      '[ -e "$storage/ran-4" ]; }; do sleep 0.1; done\n',
         "t/3": RAN, "t/4": RAN}


class AConfirmedRedStartsNoWaitingPiece(unittest.TestCase):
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

    def red_beside_a_piece(self, tests):
        """A member checked, test 2 released once test 1, failing alone too, held back 3 and 4."""
        self.line = Line(tests)
        self.addCleanup(self.line.close)
        self.home = self.line.home
        self.home.env.pop("AK_MAX_RUNS")     # heavy suite turns, which it turns off
        self.line.member({"api.txt": "x\n"})
        lander = self.home.spawn("run", "--lander", self.line.line,
                                 env={"AK_HOST_READINGS": READINGS})
        self.until(lander, lambda: ("alone", "") in self.line.runs(), "test 1 run alone")
        # A turn goes back to the host only once no piece waits to start: here while 2/4 runs.
        self.until(lander, self.given_back, "a turn given back")
        self.assertEqual(sorted(self.started()), ["1/4", "2/4"])
        (self.line.rig.path / ".git" / "release").touch()
        self.assertEqual(lander.wait(timeout=300), 0, self.home.log("spawn-1.err").read_text())

    def test_a_red_confirmed_alone_ends_the_pieces_started_and_starts_none_waiting(self):
        self.red_beside_a_piece(TESTS)
        fix = self.line.verdict(1)["fix"]
        self.assertEqual((fix["piece"], fix["tests"]), ("1/4", ["1"]), fix)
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

    def test_a_red_gone_once_the_started_pieces_ended_starts_those_held_back_and_lands(self):
        self.red_beside_a_piece({
            **TESTS, "t/1": TESTS["t/1"].replace("test !", '[ -e "$storage/ended-2" ] || test !'),
            "t/2": TESTS["t/2"] + 'touch "$storage/ended-2"\n'})
        self.assertIn("land", self.line.verdict(1))
        self.assertEqual(self.line.runs().count(("alone", "")), 2)
        self.assertEqual(sorted(self.started()), ["1/4", "1/4", "2/4", "3/4", "4/4"])


if __name__ == "__main__":
    unittest.main()
