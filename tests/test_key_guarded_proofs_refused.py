"""A `--run` proof holding an exit-0 guard is refused at hand-in, naming the guard.

A guard is a path that ends in success whatever the code does: `true` or `:` run right after
`||`, `exit 0` or `set +e`.  Its replay could call a defect fixed, or win a dispute, without
testing anything, so `ak hand-in` refuses it. Quoted text holds no guard. Run the program
`AK_BIN` names through tests/fixtures/akbin.py, handing the reviewer's findings to the fixer.
"""

from functools import partial
import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home

GUARDED = {"python3 t.py || true": "|| true", "false || LC_ALL=C :": "|| :",
           "set +e; false": "set +e", "(false)||:": "|| :", "false;>/dev/null exit 0": "exit 0"}
TAKEN = ["grep -q 'exit 0' t.sh", "printf '%s' '||' true; false"]


def turn(home, role, findings=()):
    ws = home.path / "ws"
    channel = home.write(f"{role}/hand-in.jsonl", json.dumps(
        {"kind": "turn", "workspace": str(ws), "role": role, "findings": findings}) + "\n")
    return channel, partial(home.ak, "hand-in", env={"AK_HAND_IN": str(channel)}, cwd=ws)


class GuardedProofsRefused(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = cls.enterClassContext(Home())
        cls.home.write("ws/retry.txt", "hello\n")
        channel, review = turn(cls.home, "reviewer")
        cls.results = {run: review("finding", "retry.txt:1", "fixture defect",
                                   "the fixture says so", "--run", run)
                       for run in [*GUARDED, *TAKEN]}
        cls.done = review("done")
        cls.findings = [json.loads(line) for line in channel.read_text().splitlines()[1:-1]]

    def test_a_finding_s_guarded_proof_is_refused_naming_its_guard(self):
        for run, guard in GUARDED.items():
            with self.subTest(run=run):
                result = self.results[run]
                self.assertEqual(result.code, 2, result)
                self.assertIn(f"`{guard}`", result.err)
        for run in TAKEN:
            self.assertEqual(self.results[run].code, 0, self.results[run])
        self.assertEqual(self.done.code, 0, self.done)
        self.assertEqual([row["evidence"]["run"] for row in self.findings], TAKEN)

    def test_a_dispute_s_guarded_proof_is_refused_naming_its_guard(self):
        channel, fix = turn(self.home, "fixer", self.findings)
        before = channel.read_text()
        guarded = fix("dispute", "retry.txt:1@1", "it is right", "--run", "false; exit 0")
        self.assertEqual(guarded.code, 2, guarded)
        self.assertIn("`exit 0`", guarded.err)
        self.assertEqual(channel.read_text(), before)
        taken = fix("dispute", "retry.txt:1@1", "it is right", "--run", "true")
        self.assertEqual(taken.code, 0, taken)
        _, dispute = map(json.loads, channel.read_text().splitlines())
        self.assertEqual(dispute["finding"], self.findings[0])


if __name__ == "__main__":
    unittest.main()
