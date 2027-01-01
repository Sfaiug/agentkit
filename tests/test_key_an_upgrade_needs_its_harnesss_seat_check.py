"""A harness upgrade is kept only when that harness's own seat check (`6h <harness>`) passed.

A harness that moved cannot keep its new release when `6h <harness>`, or `6h.before-enter` or
`6h.after-enter` in its place, failed on both the new release and the release before, nor when
the live gate passed while skipping `6h <harness>` as spent or as not on this host: the release
before goes back and stays, exit 1, and the result names that label.
Another harness that did not move keeps today's judgement for its own seat check: a label failing
on the release before too is excused, one way of failing never by another.  Black-box:
the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, with fake
`claude`, `codex` and `npm`, and the gates stood in for by tests/fixtures/akgates.py.
"""

from itertools import permutations
import json
from pathlib import Path
import shlex
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import Home
from fixtures.akgates import Gates

OLD, NEW, CODEX = "2.1.0", "2.2.0", "0.1.0"
CLAUDE = """#!/bin/sh
case "$1 $2" in
  "--version "*) cat {root}/claude ;;
  "install latest") echo "{new} (Claude Code)" >{root}/claude ;;
  "install "*) echo "$2 (Claude Code)" >{root}/claude ;;
  *) echo "claude: not scripted in this test" >&2; exit 1 ;;
esac
"""
CODEX_BIN = """#!/bin/sh
case "$1" in
  --version) echo "codex-cli $(cat {root}/codex)" ;;
  *) echo "codex: not scripted in this test" >&2; exit 1 ;;
esac
"""
NPM = """#!/bin/sh
case "$1 $2 $3" in
  "i -g @openai/codex@latest") echo "{codex}" >{root}/codex ;;
  "i -g @openai/codex@"*) echo "${{3#@openai/codex@}}" >{root}/codex ;;
  *) echo "npm: not scripted in this test" >&2; exit 1 ;;
esac
"""
# A seat check's labels: in general, its first line given no Enter, and one left after its Enter.
SEAT = ("6h", "6h.before-enter", "6h.after-enter")
LATER = ["e2e-fresh"] if sys.platform.startswith("linux") else []


class UpgradeNeedsItsSeatCheck(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        akconfig.write(self.home, ["opus", "astra"])
        root = self.home.root
        (root / "claude").write_text(f"{OLD} (Claude Code)\n")
        (root / "codex").write_text(f"{CODEX}\n")
        quoted = shlex.quote(str(root))
        self.home.fake("claude", CLAUDE.format(root=quoted, new=NEW))
        self.home.fake("codex", CODEX_BIN.format(root=quoted))
        self.home.fake("npm", NPM.format(root=quoted, codex=CODEX))
        self.gates = Gates(self.home)

    def update(self):
        done = self.home.ak("update", timeout=120)
        return done.code, done.out, done.err

    def release(self, name="claude"):
        return (self.home.root / name).read_text().split()[0]

    def handed(self, name="claude"):
        path = self.home.path / f".agentkit/state/harness-gates/{name}/handed"
        return json.loads(path.read_text()) if path.exists() else None

    def test_failing_own_seat_check_on_both_releases_keeps_the_old_release(self):
        for check in SEAT:
            with self.subTest(check):
                (self.home.path / ".agentkit/state/harness-gates/claude/handed").unlink(
                    missing_ok=True)
                for _ in range(2):
                    self.gates.reset()
                    self.gates.exit("live", 1, [f"{check} claude"], run=1)
                    self.gates.exit("live", 1, [f"{check} claude"], run=2)
                    code, out, err = self.update()
                    self.assertEqual(code, 1, out + err)
                    self.assertEqual(self.release("claude"), OLD)
                    self.assertNotIn("e2e-fresh", self.gates.ran())
                    self.assertIn(f"({check} claude) -- see ", err)
                self.assertIn(f"twice in a row (live): {check} claude. Log:", self.handed()["line"])
                self.assertIsNone(self.handed("codex"))

    def test_spent_own_seat_check_keeps_the_old_release(self):
        for _ in range(2):
            self.gates.reset()
            self.gates.exit("live", 0, spent=["6h claude"])
            code, out, err = self.update()
            self.assertEqual(code, 1, out + err)
            self.assertEqual(self.release("claude"), OLD)
            self.assertEqual(self.gates.ran(), ["live"])
            self.assertIn("6h claude", err)
        self.assertIn("twice in a row (live): 6h claude. Log:", self.handed()["line"])
        self.assertIsNone(self.handed("codex"))

    def test_own_seat_check_skipped_as_not_on_this_host_keeps_the_old_release(self):
        for _ in range(2):
            self.gates.reset()
            self.gates.exit("live", 0, skipped=["6h claude"])
            code, out, err = self.update()
            self.assertEqual(code, 1, out + err)
            self.assertEqual(self.release("claude"), OLD)
            self.assertEqual(self.gates.ran(), ["live"])
            self.assertIn("6h claude", err)
        self.assertIn("twice in a row (live): 6h claude. Log:", self.handed()["line"])
        self.assertIsNone(self.handed("codex"))

    def test_other_regressions_in_the_same_gate_are_judged_and_named(self):
        for spent in (False, True):
            with self.subTest(spent=spent):
                for name in ("claude", "codex"):
                    (self.home.path / f".agentkit/state/harness-gates/{name}/handed").unlink(
                        missing_ok=True)
                new = ["6h codex", "6d"] if spent else ["6h claude", "6h codex", "6d"]
                old = ["6d"] if spent else ["6h claude", "6d"]
                for _ in range(2):
                    self.gates.reset()
                    self.gates.exit("live", 1, new, run=1, spent=["6h claude"] if spent else [])
                    self.gates.exit("live", 1, old, run=2)
                    code, out, err = self.update()
                    self.assertEqual(code, 1, out + err)
                    self.assertEqual(self.release("claude"), OLD)
                    self.assertEqual(self.gates.ran(), ["live", "live"])
                    self.assertIn("(6h claude, 6h codex) -- see ", err)
                self.assertIn("twice in a row (live): 6h claude / 6h codex. Log:",
                              self.handed("claude")["line"])
                self.assertIn("twice in a row (live): 6h codex. Log:",
                              self.handed("codex")["line"])

    def test_new_only_own_seat_failure_with_standing_fault_blames_only_its_harness(self):
        quoted = shlex.quote(str(self.home.root))
        for codex_moves in (False, True):
            with self.subTest(codex_moves=codex_moves):
                for name in ("claude", "codex"):
                    (self.home.path / f".agentkit/state/harness-gates/{name}/handed").unlink(
                        missing_ok=True)
                self.home.fake("npm", NPM.format(root=quoted,
                                                 codex="0.2.0" if codex_moves else CODEX))
                for _ in range(2):
                    self.gates.reset()
                    self.gates.exit("live", 1, ["6h claude", "6d"], run=1)
                    self.gates.exit("live", 1, ["6d"], run=2)
                    code, out, err = self.update()
                    self.assertEqual(code, 1, out + err)
                    self.assertEqual(self.release("claude"), OLD)
                    self.assertEqual(self.release("codex"), CODEX)
                    self.assertEqual(self.gates.ran(), ["live", "live"])
                    self.assertIn("(6h claude) -- see ", err)
                    self.assertIn("codex: reverted" if codex_moves else "codex: unchanged", err)
                self.assertIn("twice in a row (live): 6h claude. Log:",
                              self.handed("claude")["line"])
                self.assertIsNone(self.handed("codex"))

    def test_unmoved_harnesss_seat_check_failing_on_both_releases_keeps_the_new_release(self):
        self.gates.exit("live", 1, ["6h codex"], run=1)
        self.gates.exit("live", 1, ["6h codex"], run=2)
        code, out, err = self.update()
        said = out + err
        self.assertEqual(code, 0, said)
        self.assertEqual(self.release("claude"), NEW)
        self.assertEqual(self.release("codex"), CODEX)
        self.assertEqual(self.gates.ran(), ["live", "live", *LATER])
        self.assertRegex(said, r"(?m)^update: .*live failed only agentkit's own checks \(6h codex\)")
        self.assertIsNone(self.handed())

    def test_unmoved_harnesss_seat_check_failing_another_way_before_excuses_nothing(self):
        for new, old in permutations(SEAT, 2):
            with self.subTest(new=new, old=old):
                self.gates.reset()
                self.gates.exit("live", 1, [f"{new} codex"], run=1)
                self.gates.exit("live", 1, [f"{old} codex"], run=2)
                code, out, err = self.update()
                self.assertEqual(code, 1, out + err)
                self.assertEqual(self.release("claude"), OLD)
                self.assertEqual(self.gates.ran(), ["live", "live"])
                self.assertIn(f"({new} codex) -- see ", err)

    def test_unmoved_harnesss_seat_check_spent_keeps_the_new_release(self):
        self.gates.exit("live", 0, spent=["6h codex"])
        code, out, err = self.update()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.release("claude"), NEW)
        self.assertEqual(self.release("codex"), CODEX)
        self.assertEqual(self.gates.ran(), ["live", *LATER])
        self.assertIsNone(self.handed())


if __name__ == "__main__":
    unittest.main()
