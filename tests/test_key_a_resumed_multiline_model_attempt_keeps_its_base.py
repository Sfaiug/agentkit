"""Resuming a second attempt of a model whose alias holds a line break strips `-attempt2`.

A model alias containing a line break and glob characters (`acme\\n[blue]`) is accepted by config.
When a worker handover or a fallback review runs under `executor-acme\\n[blue]` or
`reviewer-acme\\n[blue]`, is interrupted twice so its `-attempt2` directory is open with a saved
conversation, and is then resumed again, both readers strip `-attempt2` to keep the base name and
match its attempts literally without globbing: the next attempt is written under `-attempt3` on the
saved conversation, never restarted fresh or written under nested `-attempt2-attempt2`.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py.
"""

import json
import os
import signal
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_key_a_failed_reviewer_keeps_no_reviewer_out import NO_VERDICT
from test_key_writer_reviews_only_without_room import OFFLINE, meter, record, staged

MULTILINE = "acme\n[blue]"


def run_until_killed(home, args, marker, spawn_index, env=None):
    """Run `ak *args`, wait for `marker` to appear, then SIGKILL the process group."""
    proc = home.spawn(*args, env=env)
    deadline = time.monotonic() + 120
    try:
        while not marker.exists():
            if proc.poll() is not None or time.monotonic() > deadline:
                raise AssertionError(f"ak {args} never reached {marker.name}: "
                                     + home.log(f"spawn-{spawn_index}.err").read_text())
            time.sleep(0.05)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


class ResumedMultilineFallbackReview(unittest.TestCase):
    """bolt fails the review; fallback reviewer `acme\\n[blue]` is cut off on attempts 1 and 2."""

    @classmethod
    def setUpClass(cls):
        models = {"nova": {"harness": "claude", "model": "claude-nova-2"},
                  MULTILINE: {"harness": "claude", "model": "claude-acme-2"},
                  "bolt": {"harness": "codex", "model": "bolt-3"}}
        week = [meter(10, time.time() + 86400)]
        home = staged(cls, models, ["bolt", MULTILINE], {"claude": week, "codex": week},
                      workers=("nova",), claude="work", codex=NO_VERDICT)
        hit1 = home.root / "adapters" / "review-hit-1"
        hit2 = home.root / "adapters" / "review-hit-2"
        cls.fakes["claude"].behave("work", {"sh": f"touch {hit1}; sleep 60"},
                                   {"sh": f"touch {hit2}; sleep 60"}, "pass")
        task = taskfile.write(home, cls.rig.path)
        run_until_killed(home, ("run", str(task), "--no-merge", "--review", "bolt"), hit1, 1)
        cls.run_dir = taskfile.only_run(home)
        run_until_killed(home, ("run", "resume", cls.run_dir.name), hit2, 2)
        cls.done = home.ak("run", "resume", cls.run_dir.name, timeout=300)
        cls.state = record(cls.run_dir)

    def test_third_attempt_uses_base_and_resumes_saved_conversation(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        rd = self.run_dir / "round-1"
        self.assertTrue((rd / f"reviewer-{MULTILINE}-attempt3").is_dir())
        self.assertFalse((rd / f"reviewer-{MULTILINE}-attempt2-attempt2").exists())
        claude = self.fakes["claude"].runs()
        self.assertEqual([(run["role"], run["argv"][0]) for run in claude],
                         [("executor", "claude-nova-2"), ("reviewer", "claude-acme-2")])
        self.assertEqual(claude[-1]["argv"][5:], ["sid-claude-2"])
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))


class ResumedMultilineHandoverExecutor(unittest.TestCase):
    """bolt runs dry; handover executor `acme\\n[blue]` is cut off on attempts 1 and 2."""

    @classmethod
    def setUpClass(cls):
        home = Home()
        cls.addClassCleanup(home.close)
        home.env.update(OFFLINE)
        rig = Rig(home, "widgets")
        models = {"bolt": {"harness": "codex", "model": "bolt-3"},
                  MULTILINE: {"harness": "claude", "model": "claude-acme-2"},
                  "mist": {"harness": "claude", "model": "claude-mist-2"}}
        akconfig.write(home, models, workers=["bolt", MULTILINE], reviewers=["mist"])
        hit1 = home.root / "adapters" / "exec-hit-1"
        hit2 = home.root / "adapters" / "exec-hit-2"
        cls.fakes = fakeadapter.install(
            home, codex="dead",
            claude=[{"sh": f"touch {hit1}; sleep 60"}, {"sh": f"touch {hit2}; sleep 60"},
                    "work", "pass"])
        week = json.dumps({"windows": [meter(10, time.time() + 86400)]})
        for fake in cls.fakes.values():
            fake.answer("usage", week)
        task = taskfile.write(home, rig.path)
        run_until_killed(home, ("run", str(task), "--no-merge", "--exec", "bolt"), hit1, 1)
        cls.run_dir = taskfile.only_run(home)
        run_until_killed(home, ("run", "resume", cls.run_dir.name), hit2, 2)
        cls.done = home.ak("run", "resume", cls.run_dir.name, timeout=300)
        cls.state = record(cls.run_dir)

    def test_third_attempt_uses_base_and_resumes_saved_conversation(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        rd = self.run_dir / "round-1"
        self.assertTrue((rd / f"executor-{MULTILINE}-attempt3").is_dir())
        self.assertFalse((rd / f"executor-{MULTILINE}-attempt2-attempt2").exists())
        claude = self.fakes["claude"].runs()
        self.assertEqual([(run["role"], run["argv"][0]) for run in claude],
                         [("executor", "claude-acme-2"), ("reviewer", "claude-mist-2")])
        self.assertEqual(claude[0]["argv"][5:], ["sid-claude-1"])
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))


if __name__ == "__main__":
    unittest.main()
