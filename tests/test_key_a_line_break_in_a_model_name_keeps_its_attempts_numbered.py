"""A review resumed in a model's folder goes on in the next attempt, whatever the name holds.

A review that fell back to another model writes under `reviewer-<model>`, a later attempt of it
under `reviewer-<model>-attempt<n>`, and a resumed review continues in the attempt after the
latest: `-attempt3` after `-attempt2`, never an attempt of an attempt, though the model's name
holds a line break.  Here the writer, `beta` + line break + `blue`, reviews last: astra gives no
verdict twice, then beta blue gives none twice, so the run waits, and `ak run resume` asks beta
blue again.  Black-box: the program `AK_BIN` names runs from outside through
tests/fixtures/akbin.py, on a project from gitrig.py, a config from akconfig.py, a task from
taskfile.py and scripted harnesses from fakeadapter.py.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig

NAME = "beta\nblue"
NO_VERDICT = {"final": "Looks fine."}


class LineBreakInAModelName(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        cls.rig = Rig(cls.home, "widgets")
        akconfig.write(cls.home, {NAME: {"harness": "claude", "model": "blue"}, "astra": {}},
                       workers=[NAME], reviewers=["astra", NAME])
        cls.fakes = fakeadapter.install(cls.home, claude=["work", NO_VERDICT, NO_VERDICT, "pass"],
                                        codex=NO_VERDICT)
        task = taskfile.write(cls.home, cls.rig.path, "Add retry file")
        cls.parked = cls.home.ak("run", str(task), "--no-merge", timeout=300)
        cls.run_dir = taskfile.only_run(cls.home)
        cls.done = cls.home.ak("run", "resume", cls.run_dir.name, timeout=300)
        cls.state = json.loads((cls.run_dir / "run.json").read_text())

    def test_the_resumed_review_goes_on_in_the_attempt_after_the_latest(self):
        self.assertEqual(self.parked.code, 1, self.parked.out + self.parked.err)
        outs = [(call["role"], Path(call["argv"][4]).relative_to(self.run_dir / "round-1"))
                for call in self.fakes["claude"].runs()]
        reviewer = f"reviewer-{NAME}"
        self.assertEqual(outs, [("executor", Path("executor")), ("reviewer", Path(reviewer)),
                                ("reviewer", Path(f"{reviewer}-attempt2")),
                                ("reviewer", Path(f"{reviewer}-attempt3"))])

    def test_its_verdict_decides_the_run(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))
        self.assertEqual(self.state["review"]["reviewer"], NAME)


if __name__ == "__main__":
    unittest.main()
