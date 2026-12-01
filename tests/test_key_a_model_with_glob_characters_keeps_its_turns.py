"""A configured model alias with glob characters keeps its attempts and retries.

nova builds on claude; bolt on codex (another lab) and beta[1] on claude are marked to review.
bolt answers twice without a verdict, so beta[1] reviews in the same round under
`round-1/reviewer-beta[1]`.  beta[1]'s first attempt is killed mid-turn, its resumed second
attempt (`-attempt2`) is killed mid-turn with a new session, and its third attempt's resume
drops silently so the call retries in `-attempt3-retry1`, where beta[1] records token usage and
hands in PASS.  The second resume continues `-attempt2`'s session rather than losing it,
`findings_file` points at `-attempt3-retry1`, and `history.db` counts the retry's tokens.
Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py.
"""

import json
import os
import signal
import sqlite3
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import fakeadapter, taskfile
from test_key_a_failed_reviewer_keeps_no_reviewer_out import NO_VERDICT
from test_key_writer_reviews_only_without_room import meter, record, roles, staged

MODELS = {"nova": {"harness": "claude", "model": "claude-nova-2"},
          "beta[1]": {"harness": "claude", "model": "claude-beta-2"},
          "bolt": {"harness": "codex", "model": "bolt-3"}}
OWNERS = {"AK_NOTIFY_SINK": None}
USAGE = json.dumps({"type": "message", "message": {
    "id": "1", "usage": {"input_tokens": 120, "output_tokens": 30}}}) + "\n"


def kill_at(proc, marker, err_log, label):
    """Wait until the adapter touches `marker`, then kill the run process group."""
    deadline = time.monotonic() + 120
    while not marker.exists():
        if proc.poll() is not None or time.monotonic() > deadline:
            raise AssertionError(f"the run never reached {label}: " + err_log.read_text())
        time.sleep(0.1)
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


class GlobModelTurns(unittest.TestCase):
    """Fallback reviewer `beta[1]` survives two kills and a retry without losing its folders."""

    @classmethod
    def setUpClass(cls):
        week = [meter(10, time.time() + 86400)]
        home = staged(cls, MODELS, ["bolt", "beta[1]"], {"claude": week, "codex": week},
                      workers=("nova",), claude="work", codex=NO_VERDICT)
        first = home.root / "adapters" / "attempt1"
        second = home.root / "adapters" / "attempt2"
        cls.fakes["claude"].behave(
            "work",
            {"session": "sid-attempt1", "sh": f"touch {first}; sleep 60"},
            {"session": "sid-attempt2", "sh": f"touch {second}; sleep 60"},
            {"exit": 1},
            {**fakeadapter.PASS, "events": USAGE},
        )
        proc = home.spawn("run", str(taskfile.write(home, cls.rig.path)), "--no-merge", env=OWNERS)
        kill_at(proc, first, home.log("spawn-1.err"), "beta[1] attempt 1")
        cls.run_dir = taskfile.only_run(home)
        proc = home.spawn("run", "resume", cls.run_dir.name, env=OWNERS)
        kill_at(proc, second, home.log("spawn-2.err"), "beta[1] attempt 2")
        cls.done = home.ak("run", "resume", cls.run_dir.name, env=OWNERS, timeout=300)
        cls.state = record(cls.run_dir)
        with sqlite3.connect(home.path / ".agentkit/history.db") as db:
            cls.tokens = db.execute(
                "SELECT reviewer_tokens FROM runs WHERE run_id=?",
                (cls.run_dir.name,),
            ).fetchone()

    def test_resumed_attempt_and_retry_answer_and_tokens_are_kept(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(roles(self.fakes["codex"]), ["reviewer", "reviewer"])
        claude = self.fakes["claude"].runs()
        self.assertEqual([(run["role"], run["argv"][0]) for run in claude],
                         [("executor", "claude-nova-2"),
                          ("reviewer", "claude-beta-2"),
                          ("reviewer", "claude-beta-2")])
        # Attempt 3 resumed attempt 2's session; its silent exit retried in -attempt3-retry1.
        self.assertEqual(claude[1]["argv"][5:], ["sid-attempt2"])
        self.assertEqual(Path(claude[1]["argv"][4]).name, "reviewer-beta[1]-attempt3")
        self.assertEqual(Path(claude[2]["argv"][4]).name, "reviewer-beta[1]-attempt3-retry1")
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))
        self.assertEqual((self.state["reviewer"], self.state["review"]["reviewer"]),
                         ("beta[1]", "beta[1]"))
        self.assertTrue(
            self.state["findings_file"].endswith("round-1/reviewer-beta[1]-attempt3-retry1/review.md"),
            self.state["findings_file"],
        )
        self.assertEqual(self.tokens, (150,))


if __name__ == "__main__":
    unittest.main()
