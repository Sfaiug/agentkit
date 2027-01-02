"""A red check's confirmed pieces are tried before the next whole check: once narrowing blames a
member, each piece the last red whole check confirmed runs just its tests on the stack rebuilt
without it, and one failing there is narrowed to its member before any stack is checked whole
again.  So two culprits cost the suite two whole runs: on the deepest stack and on the top
rebuilt without both; checking each rebuilt top whole cost five.  Where the stacks rebuilt
without the first culprit all fit side by side, each of those left without the second is checked
whole at once.

Black-box: the program `AK_BIN` names checks a landing line from outside through
tests/fixtures/akline.py, its suite cut in pieces so that each test runs in the piece its name
begins with, however many pieces there are.  Of six members the second and the fourth each break
a test; so too, where the stacks rebuilt without the first culprit all fit side by side, do the
first and the third of four whose tasks run that suite as their own check.

Where the target itself fails a piece's tests, the other confirmed pieces are tried on it too
before the pass ends: each failing there joins the target's red, and any other blames nobody.
"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akline import RUNNER, SUITE, Line, rules

PIECES = RUNNER.replace('[ $((i % n + 1)) = "$k" ]', '[ $(((${t%%-*} - 1) % n + 1)) = "$k" ]')
# Each test fails on a tree holding the file its name ends with.
TESTS = {f"t/{name}.sh": f"test ! -f {name.split('-')[1]}.txt\n"
         for name in ("1-a", "1-b", "2-c", "3-d")}


class ARedCheckSPiecesAreTriedBeforeTheNextWholeCheck(unittest.TestCase):
    def land(self, broken, count=6, once=False):
        """One pass over `count` members, member n breaking test `broken[n]`: each sent back,
        told its own test, the others landing.  With `once` the target's suite is `true` and
        each member's task runs the pieces' suite as its `# once` check, and as many whole
        checks fit side by side as there are stacks rebuilt without the first member."""
        self.assertNotEqual(PIECES, RUNNER)
        line = Line({**TESTS, "suite.sh": PIECES, **({"AGENTS.md": rules("true")} if once else {})})
        self.addCleanup(line.close)
        if once:
            line.proven(SUITE)
            config = line.home.path / ".agentkit" / "config.toml"
            config.write_text(f"max_gates = {count - 1}\n" + config.read_text())
        for n in range(1, count + 1):
            line.member({f"member-{n}.txt": f"{n}\n",
                         **({f"{broken[n].split('-')[1]}.txt": "x\n"} if n in broken else {})})
            if once:
                (line.members[-1] / "task.md").write_text(
                    f"# fix-{n}\n\n## Done when\n```bash\n{SUITE}  # once\n```\n")
        done = line.land()
        self.assertEqual(done.code, 0, done.out + done.err)
        for n in range(1, count + 1):
            wait = line.verdict(n)
            self.assertEqual([key for key in ("land", "fix") if key in wait],
                             ["fix"] if n in broken else ["land"], (n, line.runs()))
            if n in broken:
                self.assertEqual(wait["fix"]["tests"], [f"{broken[n]}.sh"], line.runs())
        return line

    def test_two_culprits_in_two_pieces_cost_two_whole_runs(self):
        line = self.land({2: "1-a", 4: "2-c"})
        self.assertEqual(line.whole(), 2, line.runs())

    def test_two_culprits_in_one_piece_cost_two_whole_runs(self):
        line = self.land({2: "1-a", 4: "1-b"})
        self.assertEqual(line.whole(), 2, line.runs())

    def test_it_does_too_where_the_rebuilt_stacks_all_fit_side_by_side(self):
        line = self.land({1: "1-a", 3: "2-c"}, count=4, once=True)
        # the deepest stack, then both stacks left without the two culprits
        self.assertEqual(line.whole(), 3, line.runs())

    def target_red(self, target, member, *, count=1, **files):
        """One pass where the target fails the tests of the files `target` and the first of
        `count` members adds the files `member` and `files`: the tests held as the target's."""
        line = Line({**TESTS, "suite.sh": PIECES, **{f"{x}.txt": "x\n" for x in target}})
        self.addCleanup(line.close)
        line.member({"new.txt": "x\n", **{f"{x}.txt": "y\n" for x in member}, **files})
        for n in range(1, count):
            line.member({f"new-{n}.txt": "x\n"})
        done = line.land()
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(line.whole(), 1, line.runs())
        for n in range(1, count + 1):
            self.assertFalse({"fix", "land"} & line.verdict(n).keys(), line.runs())
        green = (line.members[0].parent / line.line).with_suffix(".green")
        (red,) = json.loads(green.read_text())["red"].values()
        return red["tests"]

    def test_a_target_red_in_two_pieces_names_both_after_one_whole_run(self):
        self.assertEqual(self.target_red("ac", ""), ["1-a.sh", "2-c.sh"])

    def test_a_members_own_red_beside_the_targets_is_not_the_targets(self):
        self.assertEqual(self.target_red("ac", "d", count=3), ["1-a.sh", "2-c.sh"])

    def test_a_test_the_target_lacks_is_not_the_targets(self):
        self.assertEqual(self.target_red("a", "", **{"t/2-new.sh": "false\n"}), ["1-a.sh"])

    def moved_target(self, commit_files, mutate=None):
        script = PIECES.replace(
            "code=0",
            'common=$(git rev-parse --git-common-dir)\n'
            'if test -f fresh; then echo "$share $tests" >>"$common/fresh.log"; fi\n'
            'test -e "$common/old" || { touch "$common/wanted"; '
            'while test ! -e "$common/old"; do sleep 0.1; done; }\ncode=0')
        line = Line({**TESTS, "suite.sh": script})
        self.addCleanup(line.close)
        for n, name in enumerate(("a", "c", "good"), 1):
            line.member({f"{name}.txt": "bad\n", f"change-{n}": "x\n"})
        common = line.rig.path / ".git"
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(line.land)
            try:
                deadline = time.monotonic() + 120
                while not (common / "wanted").exists():
                    self.assertFalse(task.done(), lambda: task.result())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.1)
                line.rig.commit({"fresh": "yes\n", **commit_files})
            finally:
                (common / "old").touch()
            first = task.result()
        self.assertEqual(first.code, 0, first.out + first.err)
        verdicts = lambda: [line.verdict(n).get("fix", {}).get("tests")
                            or ("land" if "land" in line.verdict(n) else None) for n in (1, 2, 3)]
        self.assertEqual(verdicts(), [["1-a.sh"], None, None])
        self.assertEqual(line.whole(), 1)
        if mutate:
            path = (line.members[0].parent / line.line).with_suffix(".passes")
            snap = json.loads(path.read_text())
            self.assertTrue(snap.get("carried"))
            mutate(snap["carried"])
            path.write_text(json.dumps(snap))
        second = line.land()
        self.assertEqual(second.code, 0, second.out + second.err)
        return line, verdicts(), (common / "fresh.log").read_text().splitlines()

    def test_moved_target_tries_confirmed_pieces_before_the_next_whole_check(self):
        for mutate, whole in ((None, 2), (lambda c: c.__setitem__("code", "e" * 40), 2),
                              (lambda c: c["parts"][0].__setitem__("piece", "9" * 5000 + "/2"), 3)):
            with self.subTest(whole=whole, mutate=bool(mutate)):
                line, verdicts, _ = self.moved_target({}, mutate)
                self.assertEqual(verdicts, [["1-a.sh"], ["2-c.sh"], "land"])
                self.assertEqual(line.whole(), whole, line.runs())

    def test_moved_target_fixing_second_test_still_lands_through_whole_check(self):
        for mutate in (None, lambda c: c.__setitem__("code", "e" * 40)):
            with self.subTest(updated=bool(mutate)):
                line, verdicts, fresh = self.moved_target({"t/2-c.sh": "true\n"}, mutate)
                self.assertEqual(verdicts, [["1-a.sh"], "land", "land"])
                self.assertEqual(line.whole(), 2, line.runs())
                self.assertTrue(fresh[0].startswith("1/1 "), fresh)

    def test_moved_target_with_new_suite_drops_old_leads(self):
        line, verdicts, _ = self.moved_target({"AGENTS.md": rules(SUITE + " moved"), "t/2-c.sh": "true\n"})
        self.assertEqual(verdicts, [["1-a.sh"], "land", "land"])
        self.assertEqual((line.whole("moved"), line.whole()), (1, 1), line.runs())


if __name__ == "__main__":
    unittest.main()
