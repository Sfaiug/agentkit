"""A seat's own pull request whose last review left one blocking finding goes on, `extra_rounds` more.

At the end of its `review_rounds` (two here), the review of a seat's own pull request whose last
round left two or fewer blocking findings hands them to the writer's model as the rounds before
did, and reviews what it pushes; a PASS there lands the PR (test_key_own_pr_fix_and_land.py).  Each extra round
ending the same way earns the next, `extra_rounds` (two) of them at most.  With three findings
left after two, the run ends FAIL, as it always did.  Black-box: the program `AK_BIN` names runs from
outside through tests/fixtures/akbin.py, from the seat of akseat.py, against the bare origin of
gitrig.py and the GitHub of fakegh.py, with scripted harnesses from fakeadapter.py.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.akseat import Seat
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

RULES = "---\ntests: test -f contrib.txt\nusers: none\n---\n# widgets\n"
FILES = ["contrib.txt", "other.txt", "third.txt", "fourth.txt", "fifth.txt"]


def finding(path):
    """A blocking finding on `path`'s first line, proven until the line reads `ready`."""
    return ["finding", f"{path}:1", "setting is wrong", "breaks callers", "--run",
            f"grep -qx ready {path}"]


ONE = {"final": "Found one.", "hand_in": [finding("contrib.txt"), ["done"]]}
THREE = {"final": "Found three.", "hand_in": [finding("contrib.txt"), finding("other.txt"),
                                             finding("third.txt"), ["done"]]}
FIVE = {"final": "Found five.", "hand_in": [*map(finding, FILES), ["done"]]}
# a fixer that fixes nothing: its done waits on the finding's proof, so it disputes the finding
DISPUTE = {"final": "Disputed.", "hand_in": [
    ["dispute", "contrib.txt:1", "not a defect", "--run", "true"], ["done"]]}
# ... and one that adds lines of its own, which the next review's further findings are on
DISPUTE_ADDING = {**DISPUTE, "write": {"other.txt": "wrong\n", "third.txt": "wrong\n"},
                  "commit": "add other.txt and third.txt"}
DISPUTE_MENDING = {**DISPUTE, "write": dict.fromkeys(FILES[1:], "ready\n"), "commit": "mend the rest"}


def reviewed(cls, claude, codex):
    """The acme seat, whose orchestrator is opus, has its own PR adding contrib.txt reviewed,
    astra reviewing and opus fixing."""
    cls.home = Home()
    cls.addClassCleanup(cls.home.close)
    cls.rig = Rig(cls.home, "widgets", files={"AGENTS.md": RULES})
    cls.gh = GitHub(cls.home)
    akconfig.write(cls.home, ["opus", "astra"], settings={"review_rounds": 2})
    cls.fakes = fakeadapter.install(cls.home, claude=claude, codex=codex)
    Seat(cls.home, "acme", cwd=cls.rig.path, asleep=True,
         record={"workers": ["opus", "astra"]}, planned=True)
    cls.head = cls.rig.branch("contrib", dict.fromkeys(FILES, "c\n"))
    url = cls.gh.open_pr(cls.rig, "contrib", title="Add contrib")
    cls.done = cls.home.ak("run", "--review-pr", url, env={"AGENTKIT_SESSION": "acme"},
                           cwd=cls.rig.path, timeout=600)
    cls.state = json.loads((taskfile.only_run(cls.home) / "run.json").read_text())


def rounds(state):
    return [(summary["round"], summary["verdict"], summary["finding_count"])
            for summary in state["round_summaries"]]


class OneLeftEveryTime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # the first leaves five, one fewer than the six that end it (`rescope_findings`)
        reviewed(cls, [DISPUTE_MENDING, DISPUTE, DISPUTE_ADDING], [FIVE, ONE])

    def test_the_run_ends_fail_after_four(self):
        self.assertEqual(self.done.code, 1, self.done.out + self.done.err)
        self.assertEqual(rounds(self.state), [(1, "FAIL", 5), *((n, "FAIL", 1) for n in (2, 3, 4))])
        self.assertEqual((self.state["state"], self.state["merged"], self.state["rounds"]),
                         ("fail", False, 2))
        self.assertEqual((self.fakes["claude"].n, self.fakes["codex"].n), (3, 4))
        # each review is posted, the third on the head the fixer before it left as it was
        posted = [review["commit"]["oid"] for review in self.gh.pr(1)["reviews"]]
        self.assertEqual(posted, [self.head, posted[1], posted[1], self.rig.head("contrib")])
        self.assertEqual(len(set(posted)), 3)
        self.assertEqual((self.gh.pr(1)["state"], self.gh.pr(1)["merge"]), ("OPEN", None))


class ThreeLeftAfterTwo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reviewed(cls, DISPUTE_ADDING, [ONE, THREE, "pass"])

    def test_the_run_ends_fail_after_two(self):
        self.assertEqual(self.done.code, 1, self.done.out + self.done.err)
        self.assertEqual(rounds(self.state), [(1, "FAIL", 1), (2, "FAIL", 3)])
        self.assertEqual((self.state["state"], self.fakes["codex"].n), ("fail", 2))
        self.assertEqual((self.gh.pr(1)["state"], self.gh.pr(1)["merge"]), ("OPEN", None))


if __name__ == "__main__":
    unittest.main()
