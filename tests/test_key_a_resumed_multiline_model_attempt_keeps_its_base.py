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
from fixtures.akbin import Home, rerun_on_tmpfs
from test_key_a_failed_reviewer_keeps_no_reviewer_out import NO_VERDICT
from test_key_writer_reviews_only_without_room import OFFLINE, meter, record, until_true

MULTILINE = "acme\n[blue]"
MODELS = {"bolt": {"harness": "codex", "model": "bolt-3"},
          MULTILINE: {"harness": "claude", "model": "claude-acme-2"}}


class ResumedMultilineAttempt(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        self.home.env.update(OFFLINE)
        self.hits = [self.home.root / "adapters" / f"hit-{i}" for i in (1, 2)]
        # The fake writes session_id before the marker. Hold the turn open until killed,
        # however long the host takes to schedule the test again.
        self.held = [{"write": {str(hit): ""}, "sh": "kill -STOP $$"} for hit in self.hits]

    def resume_twice(self, flag, claude, codex):
        home = self.home
        fakes = fakeadapter.install(home, claude=claude, codex=codex)
        week = json.dumps({"meters": [meter(10, time.time() + 86400)], "error": None})
        for fake in fakes.values():
            fake.answer("usage", week)
        # A scratch task exercises the same turn directories without replaying Git base
        # checks on every interrupted review.
        task = taskfile.write(home, "none")
        args = ("run", str(task), "--no-merge", flag, "bolt")
        for index, hit in enumerate(self.hits, 1):
            proc = home.spawn(*args)
            until_true(lambda: hit.exists() or proc.poll() is not None)
            if not hit.exists():
                self.fail(f"ak {args} never reached {hit.name}: "
                          + home.log(f"spawn-{index}.err").read_text())
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            self.run_dir = taskfile.only_run(home)
            args = ("run", "resume", self.run_dir.name)
        done = home.ak(*args, timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        state = record(self.run_dir)
        self.assertEqual((state["state"], state["verdict"]), ("pass", "PASS"))
        return fakes["claude"].runs()

    def check_attempt(self, run, session):
        base = f"{run['role']}-{MULTILINE}"
        rd = self.run_dir / "round-1"
        self.assertEqual((rd / f"{base}-attempt2/session_id").read_text(), session)
        third = rd / f"{base}-attempt3"
        self.assertTrue(third.is_dir())
        self.assertFalse((rd / f"{base}-attempt2-attempt2").exists())
        self.assertEqual(run["argv"][4:], [str(third), session])

    def test_fallback_reviewer_resumes_its_saved_conversation(self):
        models = {**MODELS, "nova": {"harness": "claude", "model": "claude-nova-2"}}
        akconfig.write(self.home, models, workers=["nova"], reviewers=["bolt", MULTILINE])
        claude = self.resume_twice("--review", ["work", *self.held, "pass"], NO_VERDICT)
        self.assertEqual([(run["role"], run["argv"][0]) for run in claude],
                         [("executor", "claude-nova-2"), ("reviewer", "claude-acme-2")])
        self.check_attempt(claude[-1], "sid-claude-2")

    def test_handover_executor_resumes_its_saved_conversation(self):
        models = {**MODELS, "mist": {"harness": "claude", "model": "claude-mist-2"}}
        akconfig.write(self.home, models, workers=["bolt", MULTILINE], reviewers=["mist"])
        claude = self.resume_twice("--exec", [*self.held, "work", "pass"], "dead")
        self.assertEqual([(run["role"], run["argv"][0]) for run in claude],
                         [("executor", "claude-acme-2"), ("reviewer", "claude-mist-2")])
        self.check_attempt(claude[0], "sid-claude-1")


if __name__ == "__main__":
    rerun_on_tmpfs()
    unittest.main()
