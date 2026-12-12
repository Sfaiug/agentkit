"""A resumed pair of two models of one lab steps aside when the new draw yields a better pair.

nova and dart are of one lab and bolt of another, the models of
tests/test_key_an_unlisted_model_is_of_its_familys_lab.py.  nova and bolt are marked to build and
dart alone to review. Bolt comes first in the builder order but its window is spent at launch,
so nova builds and dart reviews. The run is interrupted, every window refills, and it resumes:

- nova killed before it answers: bolt builds, dart reviews, and the record names the handover
  from nova to bolt as `own-lab`;
- nova killed in its done-when, after it answered: nova stays and dart reviews.

A pair of one lab that a handover left stays as it is (the owner, 1 Dec 2026: "Leave it").

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, staged
as tests/test_key_a_resumed_self_review_weighs_earlier_writers.py stages its interruption.
"""

import json
import os
import signal
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_key_a_resumed_self_review_weighs_earlier_writers import wait_for
from test_key_an_unlisted_model_is_of_its_familys_lab import MODELS
from test_key_reviewer_other_provider_first import meters
from test_key_writer_reviews_only_without_room import OFFLINE, record, roles


def stage(case, *, answered):
    """Launch nova/dart while bolt's window is spent, kill nova's turn before or after it
    answers, refill every window, and resume."""
    home = Home()
    case.addClassCleanup(home.close)
    home.env.update(OFFLINE)
    rig = Rig(home, "widgets")
    akconfig.write(home, MODELS, workers=["bolt", "nova"], reviewers=["dart"])
    if answered:
        # ending without `ak hand-in done`, nova's turn is over before done-when runs; the gate
        # and marker sit in `.git`, which done-when's box binds, so nothing dirties the worktree
        marker = rig.path / ".git" / "ak-interrupt"
        gate = rig.path / ".git" / "ak-gate"
        gate.touch()
        done_when = ("test -f retry.txt && "
                     f"{{ test ! -f {gate} || {{ touch {marker}; sleep 60; }}; }}",)
        nova = {**fakeadapter.WORK, "hand_in": ()}
    else:
        marker = home.root / "adapters" / "interrupt"
        done_when = ("test -f retry.txt",)
        nova = {"sh": f"touch {marker}; sleep 60"}
    fakes = fakeadapter.install(home, claude=nova, codex="work", opencode="pass")
    fakes["claude"].answer("usage", json.dumps(meters(10, "weekly")))
    fakes["opencode"].answer("usage", json.dumps(meters(10, "weekly")))
    fakes["codex"].answer("usage", json.dumps(meters(100, "weekly")))
    task = taskfile.write(home, rig.path, done_when=done_when)
    proc = home.spawn("run", str(task), "--no-merge")
    wait_for(marker, proc, home)
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
    if answered:
        gate.unlink()
    cache = home.path / ".agentkit" / "state" / "usage.json"
    if cache.exists():
        cache.unlink()
    for fake in fakes.values():
        fake.answer("usage", json.dumps(meters(10, "weekly")))
    fakes["claude"].behave("work")
    run_dir = taskfile.only_run(home)
    done = home.ak("run", "resume", run_dir.name, timeout=300)
    return fakes, done, record(run_dir)


class Unanswered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fakes, cls.done, cls.state = stage(cls, answered=False)

    def test_bolt_builds_and_dart_reviews(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual([(move["from"], move["to"], move["reason"])
                          for move in self.state.get("executor_history") or []],
                         [("nova", "bolt", "own-lab")])
        self.assertEqual((self.state["executor"], self.state["review"]["reviewer"]),
                         ("bolt", "dart"))
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))
        self.assertEqual(roles(self.fakes["claude"]), [])
        self.assertEqual(roles(self.fakes["codex"]), ["executor"])
        self.assertEqual(roles(self.fakes["opencode"]), ["reviewer"])


class Answered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fakes, cls.done, cls.state = stage(cls, answered=True)

    def test_nova_stays_and_dart_reviews(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(self.state.get("executor_history") or [], [])
        self.assertEqual((self.state["executor"], self.state["review"]["reviewer"]),
                         ("nova", "dart"))
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))
        self.assertEqual(roles(self.fakes["claude"]), ["executor"])
        self.assertEqual(roles(self.fakes["codex"]), [])
        self.assertEqual(roles(self.fakes["opencode"]), ["reviewer"])


if __name__ == "__main__":
    unittest.main()
