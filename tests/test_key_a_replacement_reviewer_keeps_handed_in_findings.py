"""Every reviewer turn of a review starts from the records that review handed in.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py on a
project from gitrig.py and scripted harnesses from fakeadapter.py.
"""

import json, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_key_history_db import OWNERS, read

FINDING = ["finding", "retry.txt:1", "fixture defect", "the fixture says so",
           "--run", "test ! -f retry.txt"]
SPENT = {"final": "You have hit your usage limit.", "stderr": "You have hit your usage limit.",
         "exit": 1}


class ReplacementReviewerKeepsHandedInFindings(unittest.TestCase):
    def _run(self, claude, codex, muse="pass", rounds=1, env=None):
        home = Home()
        self.addCleanup(home.close)
        rig = Rig(home, "widgets")
        akconfig.write(home, ["opus", "astra", "spark"], workers=["opus"],
                       reviewers=["astra", "spark"])
        fakes = fakeadapter.install(home, claude=claude, codex=codex, muse=muse)
        task = taskfile.write(home, rig.path, "Add retry file", front={"rounds": rounds})
        done = home.ak("run", str(task), "--exec", "opus", "--review", "astra",
                       "--no-merge", timeout=300, env=env)
        run_dir = taskfile.only_run(home)
        return home, fakes, done, run_dir, json.loads((run_dir / "run.json").read_text())

    def test_fallback_reviewer_keeps_finding_after_spent_window(self):
        _, fakes, done, _, state = self._run("work", {**SPENT, "hand_in": [FINDING]})
        self.assertEqual((done.code, state["verdict"], state["reviewer"]), (1, "FAIL", "spark"))
        self.assertEqual((fakes["codex"].n, fakes["muse"].n), (1, 1))
        self.assertEqual(state["round_summaries"][-1]["finding_count"], 1)
        self.assertEqual([r["what"] for r in state["review_records"] if r["kind"] == "finding"],
                         ["fixture defect"])
        self.assertNotIn("review_pending", state)

    def test_successor_done_accepts_predecessor_conceded_dispute(self):
        concede_spent = {**SPENT, "hand_in": [["concede", "retry.txt:1", "Fixer is right"]]}
        home, fakes, done, run_dir, state = self._run(
            ["work", "dispute"], ["fail", concede_spent], rounds=2, env=OWNERS)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual((state["verdict"], state["reviewer"]), ("PASS", "spark"))
        self.assertEqual([h["code"] for h in fakes["muse"].runs()[0]["hand_ins"]], [0])
        self.assertEqual(state["round_summaries"][-1]["finding_count"], 0)
        self.assertEqual(
            read(home, "SELECT outcome, reason FROM findings WHERE kind='dispute'"),
            [{"outcome": "conceded", "reason": "Fixer is right"}])
        self.assertIn("Conceded: Fixer is right", (run_dir / "result.md").read_text())

    def test_landing_rereview_after_saved_verdict_with_open_turn_carries_no_records(self):
        home, fakes, done, run_dir, state = self._run("work", "fail")
        self.assertEqual((done.code, state["verdict"]), (1, "FAIL"))
        self.assertNotIn("review_pending", state)
        # Leave the saved review's last turn looking open, then enter a landing re-review.
        (run_dir / "round-1/reviewer/pending").write_text("")
        state.update(state="running", verdict=None, review=None, step="reviewer", step_round=1,
                     review_pending={"round": 1, "summary": "", "record": False,
                                     "reason": "Re-review after landing."})
        (run_dir / "run.json").write_text(json.dumps(state))
        fakes["codex"].behave("pass")
        resumed = home.ak("run", "resume", run_dir.name, timeout=300)
        self.assertEqual(resumed.code, 0, resumed.out + resumed.err)
        after = json.loads((run_dir / "run.json").read_text())
        self.assertEqual(after["verdict"], "PASS")
        self.assertEqual(sum(r["kind"] == "finding" for r in after["review_records"]), 0)
        rows = [json.loads(line) for line in
                (run_dir / "round-1/reviewer-attempt2/hand-in.jsonl").read_text().splitlines()]
        self.assertEqual([r["kind"] for r in rows], ["turn", "done"])


if __name__ == "__main__":
    unittest.main()
