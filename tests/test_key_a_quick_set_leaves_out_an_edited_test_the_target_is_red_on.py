"""Once its reviewer passed it a round runs the tests its change edits but one the target is red on
now by its landing line's record: no round can fix it, and landing's whole suite checks the edits.

Owner, 6 Dec 2026, asked whether the quick set should still run such a file: "Leave it out".

Black-box, on the fixtures of tests/test_key_a_round_runs_the_tests_that_fail_most_at_landing.py
and its scene of the target red on held.sh now: the program `AK_BIN` runs two tasks in turn, the
second's change editing held.sh and old.sh, which no landing of the last 14 days was red on.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, clock, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig
from fixtures.notes import Notes
from test_key_a_reviewers_pass_runs_the_quick_set import review
from test_key_a_round_runs_its_changes_tests import SUITE
import test_key_a_round_runs_the_tests_that_fail_most_at_landing as most

TESTS = ("often", "sometimes", "held", "repaired", "flaky", "old", "untimed", "parts")
WORK = [
    {"write": {"one.txt": "1\n"}, "commit": "one", "final": "## Summary\none",
     "hand_in": [["done"]]},
    {"write": {"two.txt": "2\n", "tests/held.sh": "# two\ntrue\n", "tests/old.sh": "# two\ntrue\n"},
     "commit": "two", "final": "## Summary\ntwo", "hand_in": [["done"]]},
]


class TwoRuns(unittest.TestCase):
    landed_before = vars(most.ThreeRuns)["landed_before"]

    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        clock.standing(cls.home, "AK_ROUND_CLOCK", most.NOW)
        said = Notes()
        cls.addClassCleanup(said.close)
        cls.rig = Rig(cls.home, "widgets", files={
            "AGENTS.md": "---\nhealth: none\ntests: python3 suite.py\n---\n# widgets\n",
            "suite.py": SUITE.format(said=said.address),
            **{f"tests/{name}.sh": "true\n" for name in TESTS}})
        cls.rig.git("config", "ak.repository", "0123456789ab")
        cls.first = cls.rig.origin("rev-parse", "main^{tree}")
        GitHub(cls.home).grant(cls.rig.slug, "WRITE")
        akconfig.write(cls.home, ["opus", "astra"])
        fakeadapter.install(cls.home, claude=WORK, codex=review(said))
        cls.done, cls.notes = {}, {}
        for name in ("one", "two"):
            if name == "two":
                cls.home.write(".agentkit/state/test-times-0123456789ab.json", most.TIMES)
                cls.landed_before()
            task = taskfile.write(cls.home, cls.rig.path, f"Add {name}",
                                  done_when=(f"test -f {name}.txt",))
            cls.done[name] = cls.home.ak("run", str(task), timeout=300)
            cls.notes[name] = said.since()

    def test_an_edited_test_the_target_is_red_on_is_left_out(self):
        for name, done in self.done.items():
            self.assertEqual(done.code, 0, f"{name}: {done.out}{done.err}")
        # old.sh, then the reds of landings, held.sh left out of both; landing runs the suite
        (got,) = most.handed(self.notes["two"])
        self.assertEqual((set(got), self.notes["two"][-1]), (
            {"./tests/old.sh", "./tests/parts.sh::removed", "./tests/often.sh",
             "./tests/sometimes.sh", "./tests/repaired.sh"}, "suite whole"))


if __name__ == "__main__":
    unittest.main()
