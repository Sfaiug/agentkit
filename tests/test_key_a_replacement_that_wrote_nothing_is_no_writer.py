"""A builder a resume puts in place is no writer of the head until its first turn runs.

nova and dart are of one lab, and bolt and dash of another, the models of
tests/test_key_an_unlisted_model_is_of_its_familys_lab.py plus dash on codex.  nova and bolt
are marked to build and dash and dart to review; codex's window is spent at launch, so nova
builds and dart is picked.  nova answers and is killed in its done-when.  Before `ak run
resume`, claude is signed out and every window has room: the resume replaces nova with bolt,
which never runs a turn, so dash reviews nova's answer rather than dart.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, staged
as tests/test_key_a_resumed_pair_of_one_lab_steps_aside.py stages its interruption.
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


class ReplacementThatWroteNothingIsNoWriter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = Home()
        cls.addClassCleanup(home.close)
        home.env.update(OFFLINE)
        rig = Rig(home, "widgets")
        models = {**MODELS, "dash": {"harness": "codex", "model": "dash-3"}}
        akconfig.write(home, models, workers=["nova", "bolt"], reviewers=["dash", "dart"])
        # Ending without `ak hand-in done`, nova's turn is over before done-when runs; the gate
        # and marker sit in `.git`, which done-when's box binds, so nothing dirties the worktree.
        marker = rig.path / ".git" / "ak-interrupt"
        gate = rig.path / ".git" / "ak-gate"
        gate.touch()
        done_when = ("test -f retry.txt && "
                     f"{{ test ! -f {gate} || {{ touch {marker}; sleep 60; }}; }}",)
        nova = {**fakeadapter.WORK, "hand_in": ()}
        cls.fakes = fakeadapter.install(home, claude=nova, codex="pass", opencode="pass")
        cls.fakes["claude"].answer("usage", json.dumps(meters(10, "weekly")))
        cls.fakes["opencode"].answer("usage", json.dumps(meters(10, "weekly")))
        cls.fakes["codex"].answer("usage", json.dumps(meters(100, "weekly")))
        task = taskfile.write(home, rig.path, done_when=done_when)
        proc = home.spawn("run", str(task), "--no-merge")
        try:
            wait_for(marker, proc, home)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        gate.unlink()
        state_dir = home.path / ".agentkit" / "state"
        for lock in state_dir.glob("*-probe.lock"):
            lock.unlink()
        (state_dir / "usage.json").unlink(missing_ok=True)
        cls.fakes["claude"].answer("auth", "signed out", 1)
        for fake in cls.fakes.values():
            fake.answer("usage", json.dumps(meters(10, "weekly")))
        run_dir = taskfile.only_run(home)
        cls.done = home.ak("run", "resume", run_dir.name, timeout=300)
        cls.state = record(run_dir)

    def test_dash_reviews_novas_answer_without_bolt_counting_as_a_writer(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual([(move["from"], move["to"])
                          for move in self.state.get("executor_history") or []],
                         [("nova", "bolt")])
        self.assertEqual(roles(self.fakes["claude"]), ["executor"])
        self.assertEqual(roles(self.fakes["opencode"]), [])
        self.assertEqual(roles(self.fakes["codex"]), ["reviewer"])
        self.assertEqual(self.state["review"]["reviewer"], "dash")
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))


if __name__ == "__main__":
    unittest.main()
