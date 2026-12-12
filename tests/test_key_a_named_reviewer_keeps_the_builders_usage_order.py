"""A launch naming its reviewer still builds on the eligible subscription model.
Opus builds and reviews when the other builder is on credits or its window is spent."""

import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import taskfile
from test_key_writer_reviews_only_without_room import (HOURS, launched, meter, record, roles,
                                                       staged)


def launch(case):
    home = case.home
    case.done = home.ak("run", str(taskfile.write(home, case.rig.path)), "--no-merge",
                        "--review", "opus", timeout=300)
    case.run_dir = taskfile.only_run(home)
    case.state = record(case.run_dir)


class AnotherLabsPaygExecutorStaysOut(unittest.TestCase):
    """opus on a subscription below pace and astra on credits build; opus is named to review."""

    @classmethod
    def setUpClass(cls):
        week = time.time() + 86400
        staged(cls, {"opus": {}, "astra": {"mode": "payg"}}, ["opus", "astra"],
               {"claude": [meter(10, week)], "codex": [meter(10, week)]},
               workers=["opus", "astra"], claude="work", codex="work")
        launch(cls)

    def test_opus_builds_and_reviews(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(launched(self.done), ("opus", "opus"))
        self.assertEqual(roles(self.fakes["codex"]), [])
        self.assertEqual(roles(self.fakes["claude"]), ["executor", "reviewer"])
        self.assertEqual((self.state["executor"], self.state["review"]["reviewer"]),
                         ("opus", "opus"))
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))


class OwnLabsPaygExecutorStaysOut(unittest.TestCase):
    """opus on a subscription below pace and fable, on credits of opus's lab, build; opus is
    named to review."""

    @classmethod
    def setUpClass(cls):
        week = time.time() + 86400
        scoped = {**meter(10, week), "name": "weekly_scoped", "scope": "Fable"}
        staged(cls, {"opus": {}, "fable": {"mode": "payg"}}, ["opus"],
               {"claude": [meter(10, week), scoped]},
               workers=["opus", "fable"], claude=["work", "pass"])
        launch(cls)

    def test_opus_builds_and_reviews_its_own_work(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(launched(self.done), ("opus", "opus"))
        self.assertEqual([(run["role"], run["argv"][0]) for run in self.fakes["claude"].runs()],
                         [("executor", "claude-opus-5-5"), ("reviewer", "claude-opus-5-5")])
        self.assertEqual((self.state["executor"], self.state["review"]["reviewer"]),
                         ("opus", "opus"))
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))


class AnotherLabsExecutorIsSpent(unittest.TestCase):
    """opus and astra build, astra with nothing left; opus is named to review."""

    @classmethod
    def setUpClass(cls):
        week = time.time() + 86400
        staged(cls, ["opus", "astra"], ["opus"],
               {"claude": [meter(10, week)],
                "codex": [meter(100, time.time() + 3600, HOURS), meter(10, week)]},
               workers=["opus", "astra"], claude=["work", "pass"], codex="work")
        launch(cls)

    def test_with_the_other_labs_executor_spent_opus_builds_and_reviews(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(launched(self.done), ("opus", "opus"))
        self.assertEqual(roles(self.fakes["codex"]), [])
        self.assertEqual(roles(self.fakes["claude"]), ["executor", "reviewer"])
        self.assertEqual((self.state["executor"], self.state["review"]["reviewer"]),
                         ("opus", "opus"))
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))


if __name__ == "__main__":
    unittest.main()
