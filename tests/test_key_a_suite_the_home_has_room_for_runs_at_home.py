"""A suite this host has a turn free for runs every piece here, and another machine with room for
the whole suite starts none; with no turn free here, or with the home's own work lacking `tests`,
the suite runs on that machine.  The owner, 24 Nov 2026: the home first, and another machine
only when it has no room.

Black-box: the program `AK_BIN` names checks a landing line from outside through
tests/fixtures/akline.py; the other machine is a fake ssh with room for four VMs, which writes
down each verb it is asked and passes each piece it runs.  Where no turn is free here, the test
holds this host's one turn, as another suite would, and AK_HOST_READINGS fits none beside it.
"""

import fcntl
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akline import Line, READINGS

FULL = json.dumps({"cpus": 4, "load": 0, "free_mb": 400})
# The words after the alias are one `bash -c <mac.sh> mac.sh <verb> ...` line.
SSH = f"""#!{sys.executable}
import shlex, sys
words = shlex.split(sys.argv[-1])
verb = words[words.index("mac.sh") + 1]
open({{asked!r}}, "a").write(verb + "\\n")
if verb == "probe":
    print("cpus 8\\nload 0\\nroom_mb 65536")
elif verb == "prepare":
    sys.stdin.buffer.read()
"""


class ASuiteTheHomeHasRoomForRunsAtHome(unittest.TestCase):
    def land(self, work=None, held=False):
        """(the shares run here, the verbs the other machine was asked)."""
        line = Line({**{f"t/{name}.sh": "true\n" for name in "abcd"},
                     "tools/helper/Containerfile": "FROM docker.io/library/alpine:3.20\n"})
        self.addCleanup(line.close)
        home = line.home
        akconfig.write(home, ["opus", "astra"],
                       settings={"suite_helper": "acme-mac", **({"work": work} if work else {})})
        home.env.update(AK_MAX_RUNS="", AK_MIN_FREE_MB="0")    # heavy suite turns
        asked = home.root / "asked"
        home.fake("ssh", SSH.format(asked=str(asked)))
        line.member({"api.txt": "x\n"})
        if held:
            turn = (home.path / ".agentkit" / "runs" / ".heavy-0.lock").open("a")
            self.addCleanup(turn.close)
            fcntl.flock(turn, fcntl.LOCK_EX)
        done = home.ak("run", "--lander", line.line, timeout=600,
                       env={"AK_HOST_READINGS": FULL if held else READINGS})
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertIn("land", line.verdict(1))
        return ([share for _, share, _ in line.runs()],
                asked.read_text().split() if asked.exists() else [])

    def test_a_turn_free_here_runs_every_piece_here(self):
        here, asked = self.land()
        count = int(here[0].split("/")[1]) if here else 0
        self.assertEqual(sorted(here), sorted(f"{k}/{count}" for k in range(1, count + 1)))
        self.assertGreater(count, 1)
        self.assertNotIn("run", asked)

    def test_no_turn_free_here_runs_it_there(self):
        here, asked = self.land(held=True)
        self.assertEqual(here, [])
        self.assertIn("run", asked)

    def test_with_the_home_s_tests_off_it_runs_there(self):
        here, asked = self.land(work=["turns"])
        self.assertEqual(here, [])
        self.assertIn("run", asked)


if __name__ == "__main__":
    unittest.main()
