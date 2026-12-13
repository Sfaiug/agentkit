"""Two harness defaults on one provider are different models of the same lab.

nova builds on claude through provider `dune`. Both reviewers run defaults on `dune` too.
Whichever comes first reviews. Only echo, claude's default at another effort, makes the
run self-reviewed. mist runs codex's default.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, on the
fixtures of tests/test_key_a_default_model_is_no_other_lab_than_its_sibling.py.

Two harnesses running one explicit model id on one provider stay one model (the owner, 28 Nov
2026: "Leave it"; `staffing.same_model`).
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_key_reviewer_other_provider_first import meters
from test_key_writer_reviews_only_without_room import OFFLINE, launched, record, roles

MODELS = {"nova": {"harness": "claude", "provider": "dune", "model": "default"},
          "mist": {"harness": "codex", "provider": "dune", "model": "default"},
          "echo": {"harness": "claude", "provider": "dune", "model": "default", "effort": "low"}}
DRAWS = (("20261127-0900", "mist"), ("20261127-0901", "echo"))


class TwoHarnessDefaultsOnOneProvider(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        home.env.update(OFFLINE)
        rig = Rig(home, "widgets")
        akconfig.write(home, MODELS, workers=["nova"], reviewers=["mist", "echo"])
        cls.fakes = fakeadapter.install(home, claude="work", codex="pass")
        cls.fakes["claude"].answer("usage", json.dumps(meters(60, "weekly")))
        cls.fakes["codex"].answer("usage", json.dumps(meters(40, "weekly")))
        cls.runs = []
        for n, (draw, first) in enumerate(DRAWS, 1):
            before = set(taskfile.runs(home))
            task = taskfile.write(home, rig.path, f"Add retry file {n}")
            done = home.ak("run", str(task), "--no-merge", env={"AK_PICK_DRAW": draw}, timeout=300)
            (run_dir,) = set(taskfile.runs(home)) - before
            status = home.ak("run", "status", run_dir.name, timeout=60)
            cls.runs.append((first, done, record(run_dir), status))

    def test_only_the_same_harness_default_is_self_reviewed(self):
        for first, done, state, status in self.runs:
            with self.subTest(first=first):
                self.assertEqual(done.code, 0, done.out + done.err)
                self.assertEqual(launched(done), ("nova", first))
                self.assertEqual(state["review"]["reviewer"], first)
                self.assertEqual(status.code, 0, status.out + status.err)
                self.assertIn(f"nova/{first}", status.out)
                self.assertEqual(f"nova/{first} self-reviewed" in status.out, first == "echo")
        self.assertEqual(roles(self.fakes["claude"]), ["executor", "executor", "reviewer"])
        self.assertEqual(roles(self.fakes["codex"]), ["reviewer"])


if __name__ == "__main__":
    unittest.main()
