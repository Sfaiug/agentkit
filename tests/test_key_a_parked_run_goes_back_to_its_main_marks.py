"""A parked run continuing on its continue-with marks resumes on its main marks once one can run.

The owner, 3 Dec 2026: "when the main model comes back, then the system should switch
automatically back from the fallback model".  A run whose builders the tick continued from
acme-one to beta-one keeps the marks they left in its record's `continued`.  Parked again with
beta-one spent and acme-one with usage again, a tick resumes it building on acme-one, its
builders acme-one and nothing continued, saying why in its log; a run whose reviewers it
continued from acme-two goes back to acme-two the same way.  With acme-one spent too it stays
parked, and a run back on acme-one continues with beta-one again once acme-one is spent again.
Black-box: runs launched and spent windows staged as
tests/test_key_a_run_continues_with_its_continue_with_marks.py stages them, each record then given
the `continued` the tick that rebound it would leave.
"""

import json
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import boxable
from test_key_a_run_continues_with_its_continue_with_marks import BARE, SEAT, launch, staged
from test_key_exhausted_resume import SPENT, WAITING, record, tick, wait_for, workspaces

ON_BETA = {"orchestrator": "acme-one", "workers": ["beta-one"], "reviewers": ["acme-two"]}


def left(run, **marks):
    """Parked `run` given the `continued` of a tick that rebound each role named off its marks."""
    (run / "run.json").write_text(json.dumps({**record(run), "continued": marks}))


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Back(unittest.TestCase):
    """beta-one refuses every turn until tomorrow; the acme models have room."""

    @classmethod
    def setUpClass(cls):
        back = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86400))
        staged(cls, {"claude": 10, "codex": 10}, claude="work",
               codex={"final": f"{SPENT} Try again at {back}.", "exit": 1})
        # the first parks for a reviewer once beta-one refuses its review, the second at launch
        cls.reviewed = launch(cls, "Add notes file", "fix-ui", BARE)
        cls.built = launch(cls, "Add retry file", "fix-api", ON_BETA)
        cls.parked = [record(run) for run in (cls.built, cls.reviewed)]
        left(cls.built, workers=["acme-one"])
        left(cls.reviewed, reviewers=["acme-two"])
        cls.out = tick(cls.home)
        for run in (cls.built, cls.reviewed):
            wait_for(lambda: record(run).get("state") not in WAITING, "ended the resumed run")
        cls.after = [record(run) for run in (cls.built, cls.reviewed)]

    def test_with_beta_one_spent_one_parks_for_a_builder_the_other_for_a_reviewer(self):
        self.assertEqual([(state["state"], state.get("step")) for state in self.parked],
                         [("exhausted", None), ("exhausted", "reviewer")])

    def test_builders_go_back_to_acme_one_and_build_there(self):
        run, state = self.built, self.after[0]
        why = "workers go back to acme-one: one of them can run again"
        self.assertIn(f"resumed {run.name}: {why}", self.out.splitlines())
        self.assertEqual((state["state"], state["executor"], state["workers"]),
                         ("pass", "acme-one", ["acme-one"]))
        self.assertFalse(state["continued"])
        self.assertIn(state["worktree"], workspaces(self.fakes["claude"]))
        self.assertIn(why, (run / "log.txt").read_text())

    def test_reviewers_go_back_to_acme_two_and_review_there(self):
        run, state = self.reviewed, self.after[1]
        why = "reviewers go back to acme-two: one of them can run again"
        self.assertIn(f"resumed {run.name}: {why}", self.out.splitlines())
        self.assertEqual((state["state"], state["reviewers"], state["review"]["reviewer"]),
                         ("pass", ["acme-two"], "acme-two"))
        self.assertFalse(state["continued"])
        self.assertIn(why, (run / "log.txt").read_text())


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Spent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        staged(cls, {"claude": 100, "codex": 100}, claude="work", codex="work")
        cls.directory = launch(cls, "Add retry file", "fix-api", ON_BETA)
        left(cls.directory, workers=["acme-one"])
        cls.out = tick(cls.home)
        cls.state = record(cls.directory)

    def test_with_acme_one_spent_too_it_stays_parked_as_it_was(self):
        self.assertEqual((self.state["state"], self.state["workers"], self.state["continued"]),
                         ("exhausted", ["beta-one"], {"workers": ["acme-one"]}))
        self.assertNotIn(f"resumed {self.directory.name}", self.out)
        self.assertNotIn(self.state["worktree"], workspaces(self.fakes["claude"]))


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Again(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        staged(cls, {"claude": 100, "codex": 10}, claude="work", codex="work")
        cls.directory = launch(cls, "Add retry file", "fix-api", SEAT)
        left(cls.directory)   # back on acme-one, as a tick going back leaves it
        cls.out = tick(cls.home)
        wait_for(lambda: record(cls.directory).get("state") not in WAITING,
                 "ended the resumed run")
        cls.state = record(cls.directory)

    def test_back_on_acme_one_and_it_spent_again_it_continues_with_beta_one_again(self):
        self.assertIn(f"resumed {self.directory.name}: workers continue with beta-one: none of "
                      "acme-one can run now", self.out.splitlines())
        self.assertEqual((self.state["state"], self.state["executor"], self.state["workers"]),
                         ("pass", "beta-one", ["beta-one"]))
        self.assertEqual(self.state["continued"], {"workers": ["acme-one"]})


if __name__ == "__main__":
    unittest.main()
