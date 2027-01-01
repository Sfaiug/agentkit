"""A red stack is narrowed by what failed: each step runs just the failing command's tests that
failed again alone, whichever command failed, and starts just ahead of the first stack running
that command; a red piece that named none is narrowed by whole checks.  A member whose rewritten
`tests:` line fails one test on every tree holding it goes to its fixer and the others land, the
suite run whole no more than three times, never for a narrowing step; one whose rewritten line
fails every piece, naming no test, goes to its fixer too and the others land.  A red only the target's suite shows narrows as before.  Blame still needs the
stack just ahead green on what failed: a member breaking a test both lines run is the one
blamed, not the member whose line runs it.
Black-box: the program `AK_BIN` names checks the line from outside through
tests/fixtures/akline.py.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akline import SUITE, Line, rules

# t2 fails on a tree holding bad.txt, t3 under the strict line only.
TESTS = {"t/t1.sh": "true\n", "t/t2.sh": "test ! -f bad.txt\n",
         "t/t3.sh": 'test "${1:-}" != strict\n', "t/t4.sh": "true\n"}


class RedStackNarrowsByWhatFailed(unittest.TestCase):
    def narrow(self, culprit, changes, rewritten=None):
        """Four members land, member n adding `changes[n]`, member 2 rewriting the `tests:` line
        to `rewritten`, a split that passed here before: the line, once checked, the `culprit`
        sent to its fixer and the others landing."""
        line = Line(TESTS)
        self.addCleanup(line.close)
        if rewritten:
            line.proven(rewritten)
            changes = {**changes, 2: {"AGENTS.md": rules(rewritten)}}
        for n in range(1, 5):
            line.member({f"member-{n}.txt": f"{n}\n", **changes.get(n, {})})
        done = line.land()
        self.assertEqual(done.code, 0, done.out + done.err)
        for n in range(1, 5):
            self.assertEqual([key for key in ("land", "fix") if key in line.verdict(n)],
                             ["fix"] if n == culprit else ["land"], (n, line.runs()))
        return line

    def test_a_rewritten_tests_line_failing_one_test_narrows_by_that_test_alone(self):
        line = self.narrow(2, {}, f"{SUITE} strict")
        self.assertLessEqual(line.whole(), 3, line.runs())
        self.assertEqual(line.verdict(2)["fix"]["tests"], ["t3.sh"])

    def test_a_red_only_the_targets_suite_shows_narrows_by_its_tests_alone(self):
        line = self.narrow(3, {3: {"bad.txt": "bad\n"}})
        self.assertLessEqual(line.whole(), 3, line.runs())
        self.assertEqual(line.verdict(3)["fix"]["tests"], ["t2.sh"])

    def test_a_rewritten_tests_line_failing_every_piece_narrows_by_whole_checks(self):
        # every piece of the rewritten line fails as it starts, naming no test as failed
        self.narrow(2, {}, f"{SUITE} unnamed; false")

    def test_a_test_broken_for_both_lines_blames_the_member_breaking_it(self):
        # member 2's line fails no test of its own: only t2, which member 1 breaks for both
        line = self.narrow(1, {1: {"bad.txt": "bad\n"}}, f"{SUITE} again")
        self.assertEqual(line.verdict(1)["fix"]["tests"], ["t2.sh"])


if __name__ == "__main__":
    unittest.main()
